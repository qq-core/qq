#!/usr/bin/env python3
"""Measure cold, repeated, and one-edit compiler runs in an isolated cache.

By file suffix, writes counts new or replaced cache files and record_bytes sums their final sizes.
Each path counts once per run. These figures exclude temporary files and do not measure physical I/O.
"""
import argparse
from collections import Counter
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import platform
import re
import resource
import shutil
import stat
from statistics import median
import subprocess
import tempfile
import time

from measure import ROOT, host


SOURCE_DIRS = ('selfhost/src', 'selfhost/mir', 'selfhost/mir2', 'std')
RELEASE_TARGET = 'x86_64-linux'
BUILD_PHASES = re.compile(
    rb'^timings: load=(?P<load_ms>\d+\.\d\d)ms check=(?P<check_ms>\d+\.\d\d)ms '
    rb'emit=(?P<emit_ms>\d+\.\d\d)ms total=(?P<total_ms>\d+\.\d\d)ms$',
)
ORIGINAL = (('disabled', False), ('cold', True), ('repeat', True))
EDITED = (('edited_disabled', False), ('first_edit', True), ('edited_repeat', True))


@dataclass(frozen=True)
class Workload:
    entry: str
    edited_file: str
    before: bytes
    after: bytes
    run_args: tuple[str, ...]
    output: tuple[bytes, bytes]
    contains_output: bool = False


SELFHOST = Workload(
    'selfhost/src/main.qq', 'selfhost/src/help.qq',
    b'Print the qq compiler version.', b'Write the qq compiler version.',
    ('help', 'version'), (b'Print the qq compiler version.', b'Write the qq compiler version.'),
    contains_output=True,
)

_GROUPS = 32
_LEAVES = 16
_FUNCTIONS = 20
_MASK = 65535
_BEFORE = b'  val += 719\n'
_AFTER = b'  val += 725\n'


def note_source(fingerprint, name, data):
    for part in (os.fsencode(name), data):
        fingerprint.update(len(part).to_bytes(8, 'little'))
        fingerprint.update(part)


def _body(add, rot, bump):
    return f''' val=n
 if (n&1)==0:
  val += {add}
 else:
  val ^= {bump}
 mixed=val^{rot}
 shifted=mixed>>3
 (mixed+shifted)&65535

'''


def _run(value, add, rot, bump):
    val = value + add if (value & 1) == 0 else value ^ bump
    mixed = val ^ rot
    return (mixed + (mixed >> 3)) & _MASK


def _chain(names):
    return ''.join(f'import {name}\n' for name in names), ''.join(f' v={name}.apply(v)\n' for name in names)


def generate(work: Path):
    tree = work / 'generated'
    tree.mkdir()
    files = {}
    original = edited = 2  # The executable path and one test argument.
    for i in range(_GROUPS * _LEAVES):
        parts = []
        for j in range(_FUNCTIONS):
            first = i == j == 0
            add = 719 if first else (i * 19 + j * 7) % 521 + 13
            rot = (i * 37 + j * 11) % 1531 + 1
            bump = (i * 31 + j * 17) % 431 + 9
            parts.append(f'f{j:02d}(n uint) uint:\n' + _body(add, rot, bump))
            original = _run(original, add, rot, bump)
            edited = _run(edited, 725 if first else add, rot, bump)
        parts.append('apply(n uint) uint:\n v=n\n')
        parts.extend(f' v=f{j:02d}(v)\n' for j in range(_FUNCTIONS))
        parts.append(' v\n')
        files[f'p{i:03d}.qq'] = ''.join(parts)
    for g in range(_GROUPS):
        imports, calls = _chain([f'p{i:03d}' for i in range(g * _LEAVES, (g + 1) * _LEAVES)])
        files[f'g{g:02d}.qq'] = imports + '\napply(n uint) uint:\n v=n\n' + calls + ' v\n'
    imports, calls = _chain([f'g{g:02d}' for g in range(_GROUPS)])
    files['main.qq'] = imports + '\nmain() uint uses io alloc:\n v=args_len()\n' + calls + ' io.println(f"{v}")\n 0\n'
    fingerprint = hashlib.sha256()
    for name, source in sorted(files.items()):
        data = source.encode()
        (tree / name).write_bytes(data)
        note_source(fingerprint, name, data)
    outputs = (f'{original}\n'.encode(), f'{edited}\n'.encode())
    if original == edited:
        raise RuntimeError('The generated edit did not change the expected result')
    workload = Workload('generated/main.qq', 'generated/p000.qq', _BEFORE, _AFTER, ('sample',), outputs)
    return workload, dict(generated_qq_files=len(files), generated_qq_lines=sum(s.count('\n') for s in files.values()),
                          generated_sha256=fingerprint.hexdigest())


def digest(path):
    with path.open('rb') as source:
        return hashlib.file_digest(source, 'sha256').hexdigest()


def copy_source(root, work, selfhost):
    directories = SOURCE_DIRS if selfhost else ('std',)
    manifests = [root / 'selfhost/qq.toml'] if selfhost else []
    paths = sorted(p for directory in directories for p in (root / directory).rglob('*.qq'))
    fingerprint = hashlib.sha256()
    lines = 0
    for source in manifests + paths:
        relative = source.relative_to(root)
        if source.is_symlink():
            raise RuntimeError(f'Expected an ordinary input file at {relative}')
        path = work / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        data = source.read_bytes()
        path.write_bytes(data)
        note_source(fingerprint, relative, data)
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
        stamp = path.lstat()
        if stat.S_ISREG(stamp.st_mode):
            records[path.relative_to(cache)] = stamp.st_ino, stamp.st_size, stamp.st_mtime_ns
    return records


def settings_for(work, cache):
    return {'PATH': '', 'QQ_STD': str(work / 'std'), 'QQ_CACHE_DIR': str(cache), 'HOME': str(work),
            'TMPDIR': str(work / 'tmp'), 'XDG_CACHE_HOME': str(work / 'xdg')}


def edit_source(work, workload):
    path = work / workload.edited_file
    original = path.read_bytes()
    stamp = path.stat()
    if original.count(workload.before) != 1 or len(workload.before) != len(workload.after):
        raise RuntimeError(f'The benchmark edit no longer matches {workload.edited_file}')
    changed = original.replace(workload.before, workload.after, 1)
    return path, original, changed, (stamp.st_atime_ns, stamp.st_mtime_ns)


def edit(path, data, times):
    path.write_bytes(data)
    os.utime(path, ns=times)
    if path.stat().st_mtime_ns != times[1]:
        raise RuntimeError(f'Could not preserve the edit timestamp of {path.name}')


def runtime(out, work, settings, workload, changed):
    result = run([out, *workload.run_args], settings, work)
    expected = workload.output[changed]
    matches = expected in result.stdout if workload.contains_output else expected == result.stdout
    if result.stderr or not matches:
        raise RuntimeError(f'Executable output did not reflect the expected source with edited={changed}')
    return result.stdout


def sample(qq, mode, work, cache, trial, workload, *, require_retained_graph=False):
    out = work / 'program'
    command = [qq, 'check', '--json', workload.entry] if mode == 'check' else [
        qq, 'build', '--release', '--timings', '-t', RELEASE_TARGET, '-o', out, workload.entry,
    ]
    settings = settings_for(work, cache)
    edited_source, original, changed, times = edit_source(work, workload)
    order, after = ORIGINAL, EDITED
    if trial % 2:
        order = order[1:] + order[:1]
    else:
        after = after[1:] + after[:1]
    rows = {}
    baseline = None
    try:
        for name, enabled in order + after:
            if name == after[0][0]:
                edit(edited_source, changed, times)
            if mode == 'build':
                out.unlink(missing_ok=True)
            before = snapshot(cache)
            usage = resource.getrusage(resource.RUSAGE_CHILDREN)
            start = time.perf_counter_ns()
            result = run(command, {**settings, 'QQ_NO_CACHE': '0' if enabled else '1'}, work)
            wall = time.perf_counter_ns() - start
            final = resource.getrusage(resource.RUSAGE_CHILDREN)
            cpu = final.ru_utime - usage.ru_utime + final.ru_stime - usage.ru_stime
            current = snapshot(cache)
            if not enabled and current != before:
                raise RuntimeError('Disabled run changed cache records')
            if require_retained_graph and enabled:
                # Compare paths and stamps to catch removals as well as replacements.
                checked = {p: stamp for p, stamp in current.items() if p.suffix in ('.graph', '.qmi')}
                if name == 'cold':
                    if {p.suffix for p in checked} != {'.graph', '.qmi'}:
                        raise RuntimeError('Cold run did not save both graph and module records')
                    baseline = checked
                elif checked != baseline:
                    raise RuntimeError(f'{name} changed the saved graph or module records')
            # Count final sizes of new or replaced records outside the timed interval.
            writes, record_bytes = Counter(), Counter()
            for path, stamp in current.items():
                if before.get(path) != stamp:
                    writes[path.suffix] += 1
                    record_bytes[path.suffix] += stamp[1]
            phases = {}
            if mode == 'build':
                phases, stderr = build_timings(result.stderr)
                build_diagnostics = (result.stdout, stderr)
                stdout = runtime(out, work, settings, workload, (name, enabled) in after)
                output = [digest(out), hashlib.sha256(stdout).hexdigest()]
                output.extend(hashlib.sha256(stream).hexdigest() for stream in build_diagnostics)
            else:
                output = [hashlib.sha256(result.stdout).hexdigest(), hashlib.sha256(result.stderr).hexdigest()]
            rows[name] = dict(wall_ms=wall / 1e6, cpu_ms=cpu * 1000, output=output,
                              writes=dict(writes), record_bytes=dict(record_bytes), **phases)
    finally:
        edit(edited_source, original, times)
    for group in (order, after):
        if len({tuple(rows[name]['output']) for name, _ in group}) != 1:
            raise RuntimeError(f'Cached output differs from disabled output in {[name for name, _ in group]}')
    if mode == 'build' and rows['disabled']['output'][0] == rows['edited_disabled']['output'][0]:
        raise RuntimeError('The edit did not change the executable')
    return rows


def verify_reference(qq, work, workload, result):
    cache = work / 'reference-cache'
    settings = {**settings_for(work, cache), 'QQ_NO_CACHE': '1'}
    path, original, changed, times = edit_source(work, workload)
    out = work / 'verified'
    receipt = work / 'verification.json'
    command = [qq, 'build', '--release', '-t', RELEASE_TARGET, '--verify-output', '--receipt', receipt,
               '-o', out, workload.entry]
    references = {}
    try:
        for revised, data, phase in ((False, original, 'disabled'), (True, changed, 'edited_disabled')):
            edit(path, data, times)
            out.unlink(missing_ok=True)
            receipt.unlink(missing_ok=True)
            run(command, settings, work)
            if snapshot(cache):
                raise RuntimeError('Verified reference wrote cache records')
            stdout = runtime(out, work, settings, workload, revised)
            actual = [digest(out), hashlib.sha256(stdout).hexdigest()]
            report = json.loads(receipt.read_text())
            if (actual != result[phase]['output'][:2] or report['backend_verified'] is not True
                    or report['artifact_sha256'] != actual[0]):
                raise RuntimeError(f'Verified reference did not match the timed output in {phase}')
            references[phase] = dict(output_sha256=actual[0], verified_functions=report['verified_functions'])
    finally:
        edit(path, original, times)
    return references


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
    parser.add_argument('--workload', choices=('selfhost', 'generated'), default='selfhost')
    parser.add_argument('--verify-reference', action='store_true', help='Verify both revisions outside the timed runs')
    parser.add_argument('--require-module-cache', action='store_true',
                        help='Fail if cold runs do not write module records')
    parser.add_argument('--require-retained-graph', action='store_true',
                        help='Require the cold graph and module files to stay unchanged across edits and repeats')
    args = parser.parse_args()
    if args.samples < 1:
        parser.error('--samples must be positive')
    if args.verify_reference and args.mode != 'build':
        parser.error('--verify-reference requires --mode build')
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        parser.error('This benchmark requires x86-64 Linux')
    qq, root = args.qq.resolve(), args.source.resolve()
    compiler_sha = digest(qq)
    with tempfile.TemporaryDirectory(prefix='qq_compile_') as data:
        work = Path(data).resolve()
        selfhost = args.workload == 'selfhost'
        inputs = copy_source(root, work, selfhost)
        workload = SELFHOST
        if not selfhost:
            workload, generated = generate(work)
            inputs.update(generated)
        (work / 'tmp').mkdir()
        results = []
        for i in range(args.samples):
            cache = work / 'cache'
            row = sample(qq, args.mode, work, cache, i, workload,
                         require_retained_graph=args.require_retained_graph)
            if args.require_module_cache and not row['cold']['writes'].get('.qmi'):
                raise RuntimeError('Cold run did not produce module records')
            if results and any(row[name]['output'] != results[0][name]['output'] for name in row):
                raise RuntimeError('Output changed between samples')
            results.append(row)
            if cache.exists():
                shutil.rmtree(cache)
        references = verify_reference(qq, work, workload, results[0]) if args.verify_reference else {}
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
                          workload=args.workload, edited_file=workload.edited_file, references=references,
                          page_cache='unchanged', medians=centers, samples=results), indent=2))


if __name__ == '__main__':
    main()
