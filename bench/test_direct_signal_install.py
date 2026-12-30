#!/usr/bin/env python3
"""Check Linux signal setup cleanup and interrupted wake writes."""

import argparse
import os
from pathlib import Path
import re
import resource
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact

ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / 'bench/fixtures/signal_install_error_linux.qq'
TARGETS = ('x86_64-linux', 'aarch64-linux', 'riscv64-linux')


def descriptor_limit():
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
        verified_artifact(receipt.read_bytes(), binary, target, release)

    def trace(args, fault=()):
        log = work / f'{target}.trace'
        cmd = [trace_tool, '-qq', '-xx', '-o', log, '-e', 'trace=rt_sigaction,write', *fault, *runner, binary, *args]
        result = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, cwd=work,
                                preexec_fn=descriptor_limit, check=False, timeout=10)
        return result, log.read_text().splitlines()

    # Find the actual registration, since process startup may also call rt_sigaction.
    def installs_handler(row):
        return row.startswith('rt_sigaction(SIGINT, {sa_handler=0x')

    healthy, rows = trace(())
    if healthy.returncode:
        raise RuntimeError(f'{target} healthy startup returned {healthy.returncode}: {healthy.stderr!r}')
    actions = [row for row in rows if row.startswith('rt_sigaction(')]
    position = next((i for i, row in enumerate(actions, 1) if installs_handler(row)), None)
    if position is None:
        raise RuntimeError(f'{target} did not register SIGINT')

    # Deliver SIGINT after registration. C11 writes a marker and direct targets write the signal.
    signal = ('-e', f'inject=rt_sigaction:signal=SIGINT:when={position + 1}')
    probe, rows = trace((), signal)
    wake = re.compile(r'(write\(\d+, "\\x[0-9a-f]{2}", 1\))\s+= (.+)')
    writes = [row for row in rows if row.startswith('write(')]
    positions = [i for i, row in enumerate(writes, 1) if (m := wake.fullmatch(row)) and m[2] == '1']
    if probe.returncode or len(positions) != 1:
        raise RuntimeError(f'{target} expected one SIGINT wake write: {writes}')
    ordinal = positions[0]
    result, rows = trace((), (*signal, '-e', f'inject=write:error=EINTR:when={ordinal}'))
    writes = [row for row in rows if row.startswith('write(')][ordinal - 1:]
    attempts = [wake.fullmatch(row) for row in writes]
    if (result.returncode or len(attempts) != 2 or not all(attempts)
            or not attempts[0][2].startswith('-1 EINTR') or '(INJECTED)' not in attempts[0][2]
            or attempts[0][1] != attempts[1][1] or attempts[1][2] != '1'):
        raise RuntimeError(f'{target} did not retry the interrupted wake write: {writes}')

    result, rows = trace(('retry',), ('-e', f'inject=rt_sigaction:error=EIO:when={position}'))
    injected = [row for row in rows if '(INJECTED)' in row]
    if len(injected) != 1 or not installs_handler(injected[0]):
        raise RuntimeError(f'{target} did not inject the intended fault: {injected}')
    if result.returncode or result.stdout or result.stderr:
        raise RuntimeError(f'{target} cleanup and retry exited {result.returncode}: '
                           f'{result.stdout!r} {result.stderr!r}')
    print(f'PASS {target} {"release" if release else "dev"} signal setup cleanup and wake retry')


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
