#!/usr/bin/env python3
"""Check interrupted and short writes to stdout and stderr on direct Linux targets."""

import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS
from test_release_traps import ROOT, run
from test_verify_programs import verify
from verify_receipts import build_probe

SOURCE = """main() uses io:
 puts("first")
 eputs("second")
 print_i(-321)
 print_u(654)
 print_f(9.25)
 puts("")
 eputs("")
"""
EXPECTED = (b'first\n-321\n654\n9.25\n\n', b'second\n\n')


def check_progress(rows):
    # An injected one-byte return consumes the first byte without writing it.
    # Reconstruct both streams from the requests, including consecutive retries.
    pending = list(EXPECTED)
    for row in rows:
        match = re.fullmatch(r'write\(([12]), "((?:\\x[0-9a-f]{2})+)", (\d+)\)\s+= 1 \(INJECTED\)', row)
        if not match:
            raise RuntimeError(f'expected a one-byte write: {row}')
        fd = int(match[1]) - 1
        data = bytes.fromhex(match[2].replace('\\x', ''))
        if len(data) != int(match[3]) or not pending[fd].startswith(data):
            raise RuntimeError(f'expected a prefix of {pending[fd]!r}: {row}')
        pending[fd] = pending[fd][1:]
    if any(pending):
        raise RuntimeError(f'incomplete write retries: {pending!r}')


def check(strace, qq, probe, source, target, release):
    runner = direct_runner(target, ROOT)
    if runner is None:
        raise RuntimeError(f'no runner for {target}')
    exe = source.with_name(target)
    verify(qq, source, target, output=exe, probe=probe, release=release)
    log = exe.with_suffix('.trace')

    def trace(expected, fault=None):
        opts = ['-e', f'inject=write:{fault}'] if fault else []
        child = run(strace, '-qq', '-xx', '-e', 'trace=write', '-o', log, *opts, *runner, exe, timeout=5)
        rows = [line for line in log.read_text().splitlines() if line.startswith('write(')]
        if (child.stdout, child.stderr) != expected:
            raise RuntimeError((target, release, fault, child.stdout, child.stderr, rows))
        return rows

    def inject(index, call, expected, written=None):
        fault = 'error=EINTR' if written is None else f'retval={written}'
        rows = trace(expected, f'{fault}:when={index}')
        hits = [i for i, row in enumerate(rows, 1) if '(INJECTED)' in row]
        result = r'-1 EINTR\b.*' if written is None else str(written)
        pattern = rf'{re.escape(call)}\s+= {result} \(INJECTED\)'
        if hits != [index] or not re.fullmatch(pattern, rows[index - 1]):
            raise RuntimeError((target, release, fault, index, call, rows))

    # Count startup writes too, as a runner can issue writes of its own.
    first = None
    offsets = [0, 0]
    short = set()
    for i, row in enumerate(trace(EXPECTED), 1):
        match = re.fullmatch(r'(write\(([12]), .*\))\s+= (\d+)', row)
        if not match:
            continue
        call, fd, n = match[1], int(match[2]), int(match[3])
        if n == 0:
            raise RuntimeError((target, release, 'empty write before newline', row))
        if first is None:
            first = i
        inject(i, call, EXPECTED)
        if n > 1:
            # An injected success suppresses the write. Only its suffix reaches the pipe.
            stream = EXPECTED[fd - 1]
            start = offsets[fd - 1]
            for written in range(1, n):
                expected = list(EXPECTED)
                expected[fd - 1] = stream[:start] + stream[start + written:]
                inject(i, call, tuple(expected), written)
            short.add(fd)
        offsets[fd - 1] += n
    if offsets != list(map(len, EXPECTED)) or short != {1, 2}:
        raise RuntimeError((target, 'incomplete write trace', offsets, short))
    rows = trace((b'', b''), f'retval=1:when={first}+')
    check_progress(rows[first - 1:])
    print(f'PASS {target} {"release" if release else "dev"} interrupted and short print writes')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, required=True)
    parser.add_argument('--target', choices=TARGETS, action='append')
    args = parser.parse_args()
    strace = shutil.which('strace')
    if not strace:
        parser.error('strace is required for Linux write injection')
    os.environ.update(QQ_STD=str(ROOT / 'std'), QQ_NO_CACHE='1', LC_ALL='C')
    with tempfile.TemporaryDirectory(prefix='qq-print-') as directory:
        source = Path(directory) / 'output.qq'
        source.write_text(SOURCE)
        qq = args.qq.resolve()
        host = next((t for t in TARGETS if direct_runner(t, ROOT) == ()), None)
        probe = build_probe(qq, ROOT, source.parent, os.environ, direct=host is not None, target=host)
        for target in args.target or TARGETS:
            for release in (False, True):
                check(strace, qq, probe, source, target, release)


if __name__ == '__main__':
    main()
