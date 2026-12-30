#!/usr/bin/env python3
"""Check interrupted and short writes to stdout and stderr on direct Linux targets."""

import argparse
import os
from pathlib import Path
import re
import shutil
import tempfile

from direct_host import direct_runner, verified_artifact
from test_release_traps import ROOT, run

TARGETS = ("x86_64-linux", "aarch64-linux")

SOURCE = """main() uses io:
 puts("first")
 eputs("second")
 print_i(-321)
 print_u(654)
 print_f(9.25)
"""
EXPECTED = (b'first\n-321\n654\n9.25\n', b'second\n')


def check(strace, qq, source, target, release):
    runner = direct_runner(target, ROOT)
    if runner is None:
        raise RuntimeError(f'no runner for {target}')
    exe = source.with_name(target)
    flags = ['--release'] if release else []
    build = run(qq, 'build', '-t', target, *flags, '--verify-output', '--receipt', '-', '-o', exe, source)
    verified_artifact(build.stdout, exe, target, release)
    log = exe.with_suffix('.trace')

    def trace(expected, fault=None):
        opts = ['-e', f'inject=write:{fault}'] if fault else []
        child = run(strace, '-qq', '-e', 'trace=write', '-o', log, *opts, *runner, exe, timeout=5)
        rows = [line for line in log.read_text().splitlines() if line.startswith('write(')]
        if (child.stdout, child.stderr) != expected or (fault and not any('(INJECTED)' in row for row in rows)):
            raise RuntimeError((target, release, fault, child.stdout, child.stderr, rows))
        return rows

    # Count startup writes too, as a runner can issue writes of its own.
    offsets = [0, 0]
    for i, row in enumerate(trace(EXPECTED), 1):
        match = re.fullmatch(r'write\(([12]), .*\)\s+= (\d+)', row)
        if not match:
            continue
        fd, n = map(int, match.groups())
        trace(EXPECTED, f'error=EINTR:when={i}')
        if n > 1:
            # An injected success suppresses the write. Only its suffix reaches the pipe.
            stream = EXPECTED[fd - 1]
            start = offsets[fd - 1]
            expected = list(EXPECTED)
            expected[fd - 1] = stream[:start] + stream[start + 1:]
            trace(tuple(expected), f'retval=1:when={i}')
        offsets[fd - 1] += n
    if offsets != list(map(len, EXPECTED)):
        raise RuntimeError((target, 'incomplete write trace', offsets))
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
        for target in args.target or TARGETS:
            for release in (False, True):
                check(strace, args.qq.resolve(), source, target, release)


if __name__ == '__main__':
    main()
