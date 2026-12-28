#!/usr/bin/env python3
"""Check that explicit exit flushes C output and runs handlers in hosted ELF programs."""

import argparse
from pathlib import Path
import subprocess
import sys
import tempfile

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ('x86_64-linux', 'aarch64-linux')
SOURCE = r'''
extern "__cxa_atexit" register_exit(cb fn(*byte),arg,dso *byte) i32 uses mem
extern "puts" buffered(s const *byte) i32 uses io mem

report(_arg *byte) uses io: puts("atexit-ok")

main() int uses io mem:
 if register_exit(report,0 as *byte,0 as *byte)!=0: return 90
 if buffered("buffered-ok\0".ptr)<0: return 91
 if args_len()>1: exit(17)
 17
'''


def exercise(qq, target, sysroot, work):
    runner = direct_runner(target, ROOT)
    if target == 'x86_64-linux' and runner != ():
        runner = None
    if runner and target == 'aarch64-linux':
        if (sysroot / 'lib/ld-linux-aarch64.so.1').is_file():
            runner = (*runner, '-L', str(sysroot))
        else:
            runner = None
    work.mkdir()
    empty = work / 'empty'
    empty.mkdir()
    src = work / 'main.qq'
    src.write_text(SOURCE, encoding='utf-8')
    (work / 'qq.toml').write_text('name="elf-exit-test"\nversion="1.0.0"\n', encoding='utf-8')
    settings = {'PATH': str(empty), 'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1'}
    for mode in ('checked', 'release'):
        exe = work / mode
        opts = ('--release',) if mode == 'release' else ()
        subprocess.run([qq, 'build', '-t', target, '--verify-output', *opts, '-o', exe, src],
                       cwd=work, env=settings, check=True, timeout=45)
        if runner is None:
            print(f'PASS {target} {mode} ELF verification, SKIP execution without a glibc runner')
            continue
        for arg in ((), ('explicit',)):
            result = subprocess.run([*runner, exe, *arg], cwd=work, env=settings, capture_output=True, timeout=15)
            expected = (17, b'atexit-ok\nbuffered-ok\n', b'')
            if (result.returncode, result.stdout, result.stderr) != expected:
                raise AssertionError((target, mode, arg, result))
        print(f'PASS {target} {mode} exit flushes C stdout and runs the registered handler')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--target', choices=TARGETS, action='append')
    parser.add_argument('--aarch64-sysroot', type=Path, default=Path('/usr/aarch64-linux-gnu'))
    args = parser.parse_args()
    if sys.platform != 'linux':
        print('SKIP the hosted ELF runtime regression requires Linux')
        return
    with tempfile.TemporaryDirectory(prefix='qq-direct-elf-exit-') as directory:
        for target in dict.fromkeys(args.target or TARGETS):
            exercise(args.qq.resolve(), target, args.aarch64_sysroot.resolve(), Path(directory).resolve() / target)


if __name__ == '__main__':
    main()
