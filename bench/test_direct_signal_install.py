#!/usr/bin/env python3
"""Check Linux signal delivery across interrupted writes and installation rollback."""

import argparse
import os
from pathlib import Path
import re
import resource
import shutil
import signal
import subprocess
import tempfile

from direct_host import direct_runner, require_output
from direct_linux import TARGETS, fixture_receipt

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'bench/fixtures/signal_install_error_linux.qq'


def prepare_child():
    # Different inherited dispositions distinguish restoration from resetting both to defaults.
    signal.signal(signal.SIGINT, signal.SIG_DFL)
    signal.signal(signal.SIGTERM, signal.SIG_IGN)
    # Leave four descriptor slots after stdin, stdout and stderr.
    resource.setrlimit(resource.RLIMIT_NOFILE, (7, 7))


def check_install(compiler, trace_tool, work, target, release):
    runner = () if target == 'native' else direct_runner(target, ROOT)
    if runner is None:
        raise RuntimeError(f'no runner available for {target}')
    binary = work / target
    receipt = work / f'{target}.json'
    flags = ['--release'] if release else []
    settings = dict(os.environ, QQ_STD=str(ROOT / 'std'))
    if target != 'native':
        flags += ['--verify-output', '--receipt', receipt]
        settings['PATH'] = str(work / 'empty-path')
    subprocess.run([compiler, 'build', '-t', target, *flags, '-o', binary, SOURCE],
                   env=settings, cwd=work, timeout=30, check=True)
    if target != 'native':
        fixture_receipt(receipt.read_bytes(), binary, target, release)

    def trace(args, fault=()):
        log = work / f'{target}.trace'
        cmd = [trace_tool, '-qq', '-xx', '-o', log, '-e', 'trace=rt_sigaction,write', *fault, *runner, binary, *args]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, cwd=work,
                                preexec_fn=prepare_child, check=False, timeout=10)
        require_output(f'{target} {args} {fault}', result.returncode, result.stdout, result.stderr)
        return log.read_text().splitlines()

    # Startup also uses rt_sigaction. Count every call but select the three registrations by name.
    names = ('SIGINT', 'SIGTERM', 'SIGHUP')
    install = re.compile(r'rt_sigaction\((SIGINT|SIGTERM|SIGHUP), \{sa_handler=0x')
    actions = [row for row in trace(()) if row.startswith('rt_sigaction(')]
    positions = [(m[1], i) for i, row in enumerate(actions, 1) if (m := install.match(row)) and row.endswith('= 0')]
    if tuple(name for name, _ in positions) != names:
        raise RuntimeError(f'{target} unexpected signal registrations: {positions}')

    # Deliver SIGINT after registration. C11 writes a marker and direct targets write the signal.
    interrupt = ('-e', f'inject=rt_sigaction:signal=SIGINT:when={positions[1][1]}')
    rows = trace(('wake',), interrupt)
    wake = re.compile(r'(write\(\d+, "\\x[0-9a-f]{2}", 1\))\s+= (.+)')
    writes = [row for row in rows if row.startswith('write(')]
    writes_at = [i for i, row in enumerate(writes, 1) if (m := wake.fullmatch(row)) and m[2] == '1']
    if len(writes_at) != 1:
        raise RuntimeError(f'{target} expected one SIGINT wake write: {writes}')
    ordinal = writes_at[0]
    rows = trace(('wake',), (*interrupt, '-e', f'inject=write:error=EINTR:when={ordinal}'))
    writes = [row for row in rows if row.startswith('write(')][ordinal - 1:]
    attempts = [wake.fullmatch(row) for row in writes]
    if (len(attempts) != 2 or not all(attempts)
            or not attempts[0][2].startswith('-1 EINTR') or '(INJECTED)' not in attempts[0][2]
            or attempts[0][1] != attempts[1][1] or attempts[1][2] != '1'):
        raise RuntimeError(f'{target} did not retry the interrupted wake write: {writes}')

    # Before any handler is live the pipe can be closed. Later failures must preserve a concurrent wake.
    previous = [('SIGINT', 'SIG_DFL'), ('SIGTERM', 'SIG_IGN')]
    restore = re.compile(r'rt_sigaction\((SIGINT|SIGTERM), \{sa_handler=(SIG_DFL|SIG_IGN),.* = 0')
    for offset, (name, position) in enumerate(positions):
        mode = 'rollback' if offset else 'retry'
        delivery = ':signal=SIGINT' if offset else ''
        rows = trace((mode,), ('-e', f'inject=rt_sigaction:error=EIO{delivery}:when={position}'))
        injected = [row for row in rows if '(INJECTED)' in row]
        failed = install.match(injected[0]) if len(injected) == 1 else None
        if not failed or failed[1] != name or '-1 EIO' not in injected[0]:
            raise RuntimeError(f'{target} expected a failure registering {name}: {injected}')
        after = rows[rows.index(injected[0]) + 1:]
        changes = [row for row in after if install.match(row) or restore.fullmatch(row)]
        restored = [m.groups() for row in changes[:offset] if (m := restore.fullmatch(row))]
        if sorted(restored) != previous[:offset]:
            raise RuntimeError(f'{target} restored {restored} after {name} failed')
        retry = [m[1] for row in changes[offset:] if (m := install.match(row)) and row.endswith('= 0')]
        if len(changes) != offset + len(names) or tuple(retry) != names:
            raise RuntimeError(f'{target} did not reinstall handlers after {name} failed: {retry}')
    print(f'PASS {target} {"release" if release else "dev"} signal setup rollback and wake retry')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, required=True)
    parser.add_argument('--target', choices=('native', *TARGETS), action='append')
    args = parser.parse_args()
    trace_tool = shutil.which('strace')
    if trace_tool is None:
        parser.error('strace is required for this Linux syscall failure check')
    for release in (False, True):
        for target in args.target or ('native', *TARGETS):
            with tempfile.TemporaryDirectory(prefix='qq-signal-install-') as temp:
                check_install(args.qq.resolve(), trace_tool, Path(temp), target, release)
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
