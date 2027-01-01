#!/usr/bin/env python3
"""Exercise nested integer expressions in direct x64 code generation."""
import argparse
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from direct_host import direct_runner, require_output, verified_artifact
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
MASK = (1 << 64) - 1
PROGRAM = '''\
pack(length, distance uint) uint:
 (length & 0x3fff) | ((distance & 0x3ffff) << 14)

field(key, bits int) uint:
 (((key >> 16) & 65535) + ((bits >> (key >> 6)) & ((1 << ((key >> 12) & 15)) - 1))) as uint

signed_value(a, b, c, d int) uint:
 ((a * b) - (((a - c) >> 33) ^ ((c - d) * ((b + d) - a)))) as uint

branch(x uint) uint:
 if x*x<(((257 as byte) as uint)+3): return 1
 0

mutate(p *uint) uint:
 *p = (*p * 2) ^ 1234
 *p + 2

main() uses io:
 for i in [0, 1, 2, 0x3fff, 0x4000, 0x3ffff, 0x40000, 0xffff_ffff_ffff_ffff]:
  print_u(pack(i, 0xffff_ffff_ffff_ffff - i))
 for key in [-1, 0, 4096, 4160, 61952, 65472, 69631, 131071]:
  print_u(field(key, -key - 71))
 for i in [0, 1, -1, 9223372036854775807, -9223372036854775808, -9223372036854775807]:
  print_u(signed_value(i, i, 13, -17))
 for x in [1,2]: print_u(branch(x))
 a = 99
 n = 11
 p = (mutate(&a) * 3) - ((a * 37) ^ (n - (a ^ (n + 13))))
 print_u(p)
 print_u(a)
 q = (mutate(&a) * 3) - ((0x8000_0000_0000_0000 >> a) ^ (n + 13))
 print_u(q)
'''


def signed(x):
    x &= MASK
    return x - 2**64 if x >= 2**63 else x


def expected():
    values = (0, 1, 2, 0x3fff, 0x4000, 0x3ffff, 0x40000, MASK)
    packed = [(i & 0x3fff) | (((MASK - i) & 0x3ffff) << 14) for i in values]
    keys = (-1, 0, 4096, 4160, 61952, 65472, 69631, 131071)
    fields = [((k >> 16) & 65535) + (((-k - 71) >> ((k >> 6) & 63)) & ((1 << ((k >> 12) & 15)) - 1))
              for k in keys]
    values = (0, 1, -1, 2**63 - 1, -2**63, -2**63 + 1)
    arithmetic = [((i * i) - ((signed(i - 13) >> 33) ^ ((13 + 17) * ((i - 17) - i)))) & MASK for i in values]
    a = (99 * 2) ^ 1234
    p = ((a + 2) * 3 - ((a * 37) ^ (11 - (a ^ 24)))) & MASK
    b = (a * 2) ^ 1234
    q = ((b + 2) * 3 - (((1 << 63) >> (b & 63)) ^ 24)) & MASK
    return ''.join(f'{v}\n' for v in (*packed, *fields, *arithmetic, 1, 0, p, a, q)).encode()


def check_registers(binary, objdump):
    asm = subprocess.check_output([objdump, '-d', '-M', 'intel', '--no-show-raw-insn', binary], text=True)
    # Release output has no symbols. The first two functions are pack and field.
    text = asm.partition('<.text>:\n')[2]
    bodies = re.split(r'\bret\b', text, maxsplit=2)
    if len(bodies) != 3:
        raise AssertionError(asm[:1200])
    if not {'0x3fff', '0x3ffff'} <= set(re.findall(r'\b0x[0-9a-f]+\b', bodies[0])):
        raise AssertionError(bodies[0])
    if len(re.findall(r'\bcl\b', bodies[1])) != 2:
        raise AssertionError(bodies[1])
    for body in bodies[:2]:
        if re.search(r'\[(?:r|e)(?:bp|sp)[\s\-+\]]', body, re.IGNORECASE):
            raise AssertionError(body)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--objdump', default=_objdump_cmd())
    args = parser.parse_args()
    target = 'x86_64-linux'
    runner = direct_runner(target, ROOT)
    if runner is None:
        raise SystemExit('A native x86-64 Linux or Blink runner is required')
    with TemporaryDirectory(prefix='qq-x64-scalar-rhs-') as directory:
        tmp = Path(directory)
        source = tmp / 'probe.qq'
        source.write_text(PROGRAM, encoding='utf-8')
        child_env = dict(os.environ)
        child_env.setdefault('QQ_STD', str(ROOT / 'std'))
        for mode in ('dev', 'release'):
            out = tmp / mode
            receipt = out.with_suffix('.json')
            flag = ['--release'] if mode == 'release' else []
            subprocess.run([args.qq.resolve(), 'build', '-t', target, '--verify-output', *flag,
                            '--receipt', receipt, '-o', out, source], check=True, env=child_env)
            verified_artifact(receipt.read_bytes(), out, target, mode == 'release')
            got = subprocess.run([*runner, out], capture_output=True, timeout=60)
            require_output(mode, got.returncode, got.stdout, got.stderr, expected())
            if mode == 'release':
                check_registers(out, args.objdump)
    print('PASS direct x64 nested scalar operands in dev and release')


if __name__ == '__main__':
    main()
