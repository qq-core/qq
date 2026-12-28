#!/usr/bin/env python3
"""Check that compact x86-64 Linux trap reports reach a pipe as one record."""

import argparse
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile

from direct_host import direct_runner, verified_artifact
from test_direct_trap_lines import SITES, direct_line_records, fixture
from test_release_traps import ROOT, direct_rodata, run

TARGET = 'x86_64-linux'
WRITES = re.compile(r'^(writev?)\(2,', re.M)


def require(condition, detail):
    if not condition:
        raise ValueError(detail)


def trace(strace, exe, args, expected, injection=None):
    log = exe.with_suffix('.trace')
    options = ('-e', f'inject={injection}:when=1') if injection else ()
    failure = run(strace, '-qq', '-e', 'trace=write,writev', '-o', log, *options, exe, *args, check=False)
    require((failure.returncode, failure.stdout, failure.stderr) == (1, b'', expected),
            (exe.parent.name, injection, failure))
    return WRITES.findall(log.read_text())


def check(strace, qq, folder, sites):
    source = fixture(folder, sites)
    exe = folder / TARGET
    build = run(qq, 'build', '-t', TARGET, '--release', '--verify-output',
                '--receipt', '-', '-o', exe, source)
    verified_artifact(build.stdout, exe, TARGET, release=True)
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

    calls = trace(strace, exe, args, expected)
    require(calls == ['writev'], (folder.name, 'a complete diagnostic needs one write', calls))
    syscall = 'writev'

    calls = trace(strace, exe, args, expected, f'{syscall}:error=EINTR')
    require(calls == [syscall, syscall], (folder.name, 'interrupted write must retry', calls))
    # The injected return suppresses the first write. Only its unwritten suffix should appear.
    for written in (1, len(prefix), len(expected) - 1):
        trace(strace, exe, args, expected[written:], f'{syscall}:retval={written}')
    for error in ('ENOSYS', 'EPERM'):
        calls = trace(strace, exe, args, expected, f'{syscall}:error={error}')
        require(calls == [syscall, 'write', 'write'], (exe, error, calls))
    calls = trace(strace, exe, args, b'', f'{syscall}:retval=0')
    require(calls == [syscall], (exe, 'zero result must stop', calls))


def tracing_supported(strace):
    result = run(strace, '-qq', '-o', os.devnull, '-e', 'inject=writev:error=EINTR:when=1',
                 sys.executable, '-c', 'pass', check=False)
    return result.returncode == 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--require-trace', action='store_true', help='Require a working system-call tracer')
    args = parser.parse_args()
    strace = shutil.which('strace')
    if not strace or direct_runner(TARGET, ROOT) != () or not tracing_supported(strace):
        message = 'compact trap pipe checks require native x86-64 Linux and working strace injection'
        if args.require_trace:
            parser.error(message)
        print(f'SKIP {message}')
        return
    os.environ.update(QQ_STD=str(ROOT / 'std'), QQ_NO_CACHE='1', LC_ALL='C')
    shared = SITES + tuple((f'extra{i}', 100) for i in range(14))
    with tempfile.TemporaryDirectory(prefix='qq_direct_trap_pipe_') as directory:
        root = Path(directory).resolve()
        for name, sites in (('inline', SITES[:1]), ('shared', shared)):
            check(strace, args.qq.resolve(), root / name, sites)
    print('PASS compact trap pipe reports and short-write recovery for both table layouts')


if __name__ == '__main__':
    main()
