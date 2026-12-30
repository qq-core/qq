#!/usr/bin/env python3
"""Check that compact direct Linux trap reports reach a pipe as one record."""

import argparse
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from test_direct_trap_lines import SITES, direct_line_records, fixture
from test_release_traps import ROOT, TARGETS, direct_rodata, run

WRITES = re.compile(r'^(writev?)\(2,', re.M)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def trace(strace, runner, exe, args, expected, *faults):
    log = exe.with_suffix('.trace')
    options = [arg for fault in faults for arg in ('-e', f'inject={fault}:when=1')]
    failure = run(*strace, '-o', log, *options, *runner, exe, *args, check=False)
    require((failure.returncode, failure.stdout, failure.stderr) == (1, b'', expected),
            (exe, faults, failure))
    return WRITES.findall(log.read_text())


def check(strace, qq, source, sites, target, runner):
    exe = source.with_name(target)
    build = run(qq, 'build', '-t', target, '--release', '--verify-output',
                '--receipt', '-', '-o', exe, source)
    verified_artifact(build.stdout, exe, target, release=True)
    name, line = sites[-1]
    prefix = f'qq trap 0x05 (bounds) at {name}.qq:'.encode()
    expected = prefix + f'{line}\n'.encode()
    args = ('x',) * len(sites)
    ro = direct_rodata(exe.read_bytes())
    header = ro.find(prefix) - 4
    require(header >= 0 and ro.count(prefix) == 1, (exe, prefix))
    lines = direct_line_records(ro, header, prefix)
    records = [shared for line_data, shared in lines if line_data == expected[len(prefix):]]
    require(records == [len(sites) > 1], (exe, prefix, records))

    calls = trace(strace, runner, exe, args, expected)
    require(calls == ['writev'], (exe, 'a complete diagnostic needs one write', calls))
    calls = trace(strace, runner, exe, args, expected, 'writev:error=EINTR')
    require(calls == ['writev', 'writev'], (exe, 'interrupted write must retry', calls))
    # The injected return suppresses the first write. Only its unwritten suffix should appear.
    for written in (1, len(prefix), len(expected) - 1):
        trace(strace, runner, exe, args, expected[written:], f'writev:retval={written}')
    calls = trace(strace, runner, exe, args, expected, 'writev:error=ENOSYS')
    require(calls == ['writev', 'write', 'write'], (exe, 'scalar fallback', calls))
    for fault, want in (('error=EINTR', expected), ('retval=1', expected[1:])):
        calls = trace(strace, runner, exe, args, want, 'writev:error=EPERM', f'write:{fault}')
        require(calls == ['writev', 'write', 'write', 'write'], (exe, 'scalar retry', fault, calls))
    calls = trace(strace, runner, exe, args, b'', 'writev:retval=0')
    require(calls == ['writev'], (exe, 'zero result must stop', calls))


def tracer():
    strace = shutil.which('strace')
    if strace:
        # Scope injections to stderr when supported. QEMU can write other descriptors during startup.
        for scope in (('-e', 'trace-fds=2'), ()):
            cmd = (strace, '-qq', '-e', 'trace=write,writev', *scope)
            result = run(*cmd, '-o', os.devnull, '-e', 'inject=writev:error=EINTR:when=1',
                         sys.executable, '-c', 'pass', check=False)
            if result.returncode == 0:
                return cmd


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--require-trace', action='store_true', help='Require a working system-call tracer')
    args = parser.parse_args()
    strace = tracer()
    runners = {t: direct_runner(t, ROOT, test_driver=True) for t in TARGETS}
    if not strace or all(runner is None for runner in runners.values()):
        message = 'compact trap pipe checks require a Linux runner and working strace injection'
        if args.require_trace:
            parser.error(message)
        print(f'SKIP {message}')
        return
    os.environ.update(QQ_STD=str(ROOT / 'std'), QQ_NO_CACHE='1', LC_ALL='C')
    shared = SITES + tuple((f'extra{i}', 100) for i in range(14))
    with tempfile.TemporaryDirectory(prefix='qq_direct_trap_pipe_') as directory:
        root = Path(directory).resolve()
        layouts = [(fixture(root / name, sites), sites) for name, sites in (('inline', SITES[:1]), ('shared', shared))]
        for target, runner in runners.items():
            if runner is None:
                print(f'SKIP {target} requires a native runner or QEMU')
                continue
            for source, sites in layouts:
                check(strace, args.qq.resolve(), source, sites, target, runner)
            print(f'PASS {target} compact trap pipe reports and short-write recovery for both table layouts')


if __name__ == '__main__':
    main()
