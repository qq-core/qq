#!/usr/bin/env python3
"""Measure cold, repeated, and one-edit selfhost builds or checks in an isolated cache."""
import argparse
from collections import Counter
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
from statistics import median
import subprocess
import tempfile
import time

from measure import ROOT, host


ROOT_FILE = 'selfhost/src/main.qq'
EDIT_FILE = 'selfhost/src/help.qq'
BASE_TEXT = b'Print the qq compiler version.'
EDITED_TEXT = b'Write the qq compiler version.'
SOURCE_DIRS = ('selfhost/src', 'selfhost/mir', 'std')
RECORDS = ('.ok', '.graph', '.qmi', '.obj')
RELEASE_TARGET = 'x86_64-linux'
BUILD_PHASES = re.compile(
    rb'^timings: load=(?P<load_ms>\d+\.\d\d)ms check=(?P<check_ms>\d+\.\d\d)ms '
    rb'emit=(?P<emit_ms>\d+\.\d\d)ms total=(?P<total_ms>\d+\.\d\d)ms$',
)
ORIGINAL = (('disabled', False), ('cold', True), ('repeat', True))
EDITED = (('edited_disabled', False), ('first_edit', True), ('edited_repeat', True))


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def copy_source(root, work):
    paths = sorted(p for directory in SOURCE_DIRS for p in (root / directory).rglob('*.qq'))
    fingerprint = hashlib.sha256()
    lines = 0
    for source in [root / 'selfhost/qq.toml', *paths]:
        relative = source.relative_to(root)
        if source.is_symlink():
            raise RuntimeError(f'Expected an ordinary input file at {relative}')
        path = work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = source.read_bytes()
        path.write_bytes(data)
        for part in (os.fsencode(relative), data):
            fingerprint.update(len(part).to_bytes(8, 'little'))
            fingerprint.update(part)
        if path.suffix == '.qq':
            lines += data.count(b'\n') + int(bool(data) and not data.endswith(b'\n'))
    return dict(copied_qq_lines=lines, copied_qq_files=len(paths), source_sha256=fingerprint.hexdigest())


def run(command, settings, work):
    result = subprocess.run(command, cwd=work, env=settings, capture_output=True, timeout=180)
    if result.returncode != 0:
        response = (result.stdout + result.stderr).decode(errors='replace')
        raise RuntimeError(f'{command[0]} {command[1]} returned {result.returncode}\n{response[:12000]}')
    return result


def build_timings(stderr):
    matches, diagnostics = [], []
    for line in stderr.splitlines(keepends=True):
        match = BUILD_PHASES.fullmatch(line.rstrip(b'\r\n'))
        if match:
            matches.append(match)
        else:
            diagnostics.append(line)
    if len(matches) != 1:
        raise RuntimeError(f'Expected one set of build phase timings, got {len(matches)}')
    return {phase: float(value) for phase, value in matches[0].groupdict().items()}, b''.join(diagnostics)


def snapshot(cache):
    records = {}
    for path in cache.rglob('*'):
        if path.suffix in RECORDS:
            stamp = path.stat()
            records[path.relative_to(cache)] = stamp.st_ino, stamp.st_size, stamp.st_mtime_ns
    return records


def sample(qq, mode, work, cache, trial):
    out = work / 'compiler'
    command = [qq, 'check', '--json', ROOT_FILE] if mode == 'check' else [
        qq, 'build', '--release', '--timings', '-t', RELEASE_TARGET, '-o', out, ROOT_FILE,
    ]
    settings = {'PATH': '', 'QQ_STD': str(work / 'std'), 'QQ_CACHE_DIR': str(cache), 'HOME': str(work),
                'TMPDIR': str(work / 'tmp'), 'XDG_CACHE_HOME': str(work / 'xdg')}
    edited_source = work / EDIT_FILE
    original = edited_source.read_bytes()
    changed = original.replace(BASE_TEXT, EDITED_TEXT, 1)
    if original.count(BASE_TEXT) != 1:
        raise RuntimeError(f'The benchmark edit no longer matches {EDIT_FILE}')
    stamp = edited_source.stat()
    times = (stamp.st_atime_ns, stamp.st_mtime_ns)
    order, after = ORIGINAL, EDITED
    if trial % 2:
        order = order[1:] + order[:1]
    else:
        after = after[1:] + after[:1]
    rows = {}
    try:
        for name, enabled in order + after:
            if name == after[0][0]:
                edited_source.write_bytes(changed)
                os.utime(edited_source, ns=times)
            if mode == 'build':
                out.unlink(missing_ok=True)
            before = snapshot(cache)
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.perf_counter_ns()
            result = run(command, {**settings, 'QQ_NO_CACHE': '0' if enabled else '1'}, work)
            wall = time.perf_counter_ns() - start
            final = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpu = final.ru_utime - usage.ru_utime + final.ru_stime - usage.ru_stime
            writes = Counter(f.suffix for f, mtime in snapshot(cache).items() if before.get(f) != mtime)
            if not enabled and writes:
                raise RuntimeError(f'Disabled run wrote cache records: {dict(writes)}')
            phases = {}
            if mode == 'build':
                phases, stderr = build_timings(result.stderr)
                build_diagnostics = (result.stdout, stderr)
                expected = EDITED_TEXT if name.startswith('edited_') or name == 'first_edit' else BASE_TEXT
                result = run([out, 'help', 'version'], settings, work)
                if result.stderr or expected not in result.stdout:
                    raise RuntimeError(f'Selfhost output did not reflect the expected source in {name}')
                output = [digest(out), hashlib.sha256(result.stdout).hexdigest()]
                output.extend(hashlib.sha256(stream).hexdigest() for stream in build_diagnostics)
            else:
                output = [hashlib.sha256(result.stdout).hexdigest(), hashlib.sha256(result.stderr).hexdigest()]
            rows[name] = dict(wall_ms=wall / 1e6, cpu_ms=cpu * 1000, output=output, writes=dict(writes), **phases)
    finally:
        edited_source.write_bytes(original)
        os.utime(edited_source, ns=times)
    for group in (order, after):
        if len({tuple(rows[name]['output']) for name, _ in group}) != 1:
            raise RuntimeError(f'Cached output differs from disabled output in {[name for name, _ in group]}')
    if mode == 'build' and rows['disabled']['output'][0] == rows['edited_disabled']['output'][0]:
        raise RuntimeError('The edit did not change the executable')
    return rows


def cpu_model():
    for line in Path('/proc/cpuinfo').read_text().splitlines():
        if line.startswith('model name'):
            return line.partition(':')[2].strip()
    return platform.machine()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=Path(ROOT) / 'bin/qq')
    parser.add_argument('--source', type=Path, default=Path(ROOT))
    parser.add_argument('--mode', choices=('build', 'check'), default='check')
    parser.add_argument('--samples', type=int, default=3)
    parser.add_argument('--require-module-cache', action='store_true',
                        help='Fail if cold runs do not write module records')
    args = parser.parse_args()
    if args.samples < 1:
        parser.error('--samples must be positive')
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        parser.error('This benchmark requires x86-64 Linux')
    qq, root = args.qq.resolve(), args.source.resolve()
    compiler_sha = digest(qq)
    with tempfile.TemporaryDirectory(prefix='qq_compile_') as data:
        work = Path(data).resolve()
        inputs = copy_source(root, work)
        (work / 'tmp').mkdir()
        results = []
        for i in range(args.samples):
            cache = work / 'cache'
            row = sample(qq, args.mode, work, cache, i)
            if args.require_module_cache and not row['cold']['writes'].get('.qmi'):
                raise RuntimeError('Cold run did not produce module records')
            if results and any(row[name]['output'] != results[0][name]['output'] for name in row):
                raise RuntimeError('Output changed between samples')
            results.append(row)
            if cache.exists():
                shutil.rmtree(cache)
    if digest(qq) != compiler_sha:
        raise RuntimeError('Compiler image changed during the benchmark')
    metrics = ['wall_ms', 'cpu_ms']
    if args.mode == 'build':
        metrics.extend(BUILD_PHASES.groupindex)
    centers = {name: {metric: median(row[name][metric] for row in results) for metric in metrics}
               for name in results[0]}
    print(json.dumps(dict(host=host(), cpu=cpu_model(), cores=sorted(os.sched_getaffinity(0)),
                          compiler_sha256=compiler_sha, **inputs, mode=args.mode,
                          target=RELEASE_TARGET if args.mode == 'build' else None,
                          page_cache='unchanged', medians=centers, samples=results), indent=2))


if __name__ == '__main__':
    main()
