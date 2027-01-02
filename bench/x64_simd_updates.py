"""Check ordered indexed updates and scalar fallback on x86-64."""
from __future__ import annotations

import re
from pathlib import Path

from direct_host import verified_artifact
from validate_bins import _objdump_cmd


UPDATE = r'''
import std/io

ordered_add(src const []i32, dst []i32, counts []word):
 for i..src.len:
  x = src[i]
  ix = ((x & 31) + 3) >> 1
  dst[i] = x * 3 - 1
  counts[ix as uint] += 7

ordered_xor(src const []u32, dst []u32, flags []u16):
 for i..src.len:
  x = src[i]
  dst[i] = x + 1
  flags[(x & 7) as uint] ^= 0x8003

ordered_dec(src const []i32, dst []i32, counts []byte):
 for i..src.len:
  x = src[i]
  dst[i] = x + 17
  counts[(x & 3) as uint]--

after_store(src const []i32, dst []i32, counts []word):
 for i..src.len:
  x = src[i]
  dst[i] = x + 17
  counts[(dst[i] & 15) as uint]++

unbounded(src const []i32, dst []i32, counts []word):
 for i..src.len:
  x = src[i]
  dst[i] = x + 9
  counts[(x + 1) as uint]++

mix_six(dst []i32, a, b, c, d, e, f const []i32):
 for i..dst.len:
  dst[i] = a[i] + b[i] - c[i] + d[i] - e[i + 3] + f[i] + e[i]

main() uses io alloc:
 src i32[263]
 out i32[263]
 usrc u32[263]
 uout u32[263]
 for i..src.len:
  src[i] = ((i * 0x48590d83 + 0x7fffffff) as u32) as i32
  usrc[i] = (i * 0x19660d + 0xffffffff) as u32
 words word[24]
 flags u16[8]
 bytes byte[4]
 for i..words.len: words[i] = 0xfffffff0 as word
 for i..bytes.len: bytes[i] = 3
 for n in 0..8: ordered_add(src[..n], out[..n], words[..])
 ordered_add(src[..], out[..], words[..])
 signed_sum = 0 as int
 for i..src.len: signed_sum += (out[i] as int) * (i as int + 1)
 io.println(f"{signed_sum} {words[0]} {words[1]} {words[8]} {words[17]}")
 ordered_xor(usrc[..], uout[..], flags[..])
 unsigned_sum = 0 as uint
 for i..usrc.len: unsigned_sum += (uout[i] as uint) * (i + 1)
 io.println(f"{unsigned_sum} {flags[0]} {flags[1]} {flags[7]}")
 ordered_dec(src[..], out[..], bytes[..])
 for i..bytes.len: io.println(f"{bytes[i]}")
 late word[16]
 after_store(src[..], out[..], late[..])
 for i..late.len: io.println(f"{late[i]}")
 safe i32[9]
 small word[24]
 for i..safe.len: safe[i] = (i & 3) as i32
 unbounded(safe[..], out[..9], small[..])
 io.println(f"{small[1]} {small[2]} {small[3]} {small[4]}")
 short word[3]
 for i..safe.len: safe[i] = 0
 ordered_add(safe[..], out[..9], short[..])
 io.println(f"{short[0]} {short[1]} {short[2]}")
 for i..84: src[i] ^= (i * i) as i32
 mix_six(out[..13], src[..13], src[13..26], src[26..39], src[39..52], src[52..68], src[68..84])
 for i..13: io.println(f"{out[i]}")
'''

ALIAS = r'''
import std/io

overlap(src const []i32, dst []i32, counts []i32):
 for i..src.len:
  x = src[i]
  dst[i] = x + 2
  counts[(x & 7) as uint] += 3

main() uses io alloc:
 buf i32[24]
 for i..buf.len: buf[i] = (i & 7) as i32
 trust:
  p = buf.ptr
  overlap(p[..9], p[12..21], p[3..11])
 for i..buf.len: io.println(f"{buf[i]}")
 for i..buf.len: buf[i] = (i & 7) as i32
 trust:
  p = buf.ptr
  overlap(p[..9], p[12..21], p[15..23])
 for i..buf.len: io.println(f"{buf[i]}")
'''

TRAP = r'''
bounded(src const []i32, dst []i32, counts []word):
 for i..src.len:
  x = src[i]
  dst[i] = x + 17
  counts[(x & 7) as uint]--
main() int:
 src i32[9]
 dst i32[9]
 counts word[4]
 src[2] = 7
 bounded(src[..], dst[..], counts[..])
 0
'''


def signed(value, width):
    return ((value + (1 << (width - 1))) % (1 << width)) - (1 << (width - 1))


def expected_update():
    n = 263
    src = [signed(i * 0x48590d83 + 0x7fffffff, 32) for i in range(n)]
    usrc = [(i * 0x19660d + 0xffffffff) % (1 << 32) for i in range(n)]
    words = [0xfffffff0] * 24
    for length in (*range(8), n):
        for x in src[:length]:
            k = ((x & 31) + 3) >> 1
            words[k] = (words[k] + 7) % (1 << 32)
    total = sum(signed(x * 3 - 1, 32) * (i + 1) for i, x in enumerate(src))
    ret = [' '.join(map(str, (total, words[0], words[1], words[8], words[17])))]
    flags = [0] * 8
    for x in usrc:
        flags[x & 7] ^= 0x8003
    total = sum((x + 1) % (1 << 32) * (i + 1) for i, x in enumerate(usrc))
    ret.append(' '.join(map(str, (total, flags[0], flags[1], flags[7]))))
    counts = [3] * 4
    for x in src:
        counts[x & 3] = (counts[x & 3] - 1) % 256
    ret.extend(map(str, counts))
    late = [0] * 16
    for x in src:
        late[(x + 17) & 15] += 1
    ret.extend(map(str, late))
    ret.extend(['3 2 2 2', '0 63 0'])
    for i in range(13):
        a, b, c, d, e, f, shifted = (src[i + j] ^ ((i + j) ** 2) for j in (0, 13, 26, 39, 52, 68, 55))
        ret.append(str(signed(a + b - c + d - shifted + f + e, 32)))
    return ('\n'.join(ret) + '\n')


def expected_alias():
    ret = []
    for start in (3, 15):
        b = [i & 7 for i in range(24)]
        for i in range(9):
            x = b[i]
            b[12 + i] = x + 2
            b[start + (x & 7)] += 3
        ret.extend(map(str, b))
    return ('\n'.join(ret) + '\n')


def check_selection(exe, env, run):
    tool = _objdump_cmd()
    option = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
    for name, op in (("ordered_add", "add"), ("ordered_xor", "xor"), ("ordered_dec", "dec"),
                     ("after_store", ""), ("unbounded", ""), ("mix_six", "mix")):
        body = run([tool, "-d", f"{option}={name}", str(exe)], env).stdout
        if f"<{name}>:" not in body:
            raise AssertionError(f"missing function in {exe.name}: {name}")
        if op == "mix":
            if "paddd" not in body or "psubd" not in body:
                raise AssertionError(f"expected vector addition and subtraction in {exe.name}: {name}")
            continue
        if not op:
            if "movups" in body:
                raise AssertionError(f"expected scalar fallback in {exe.name}: {name}")
            continue
        lanes = re.findall(rf"\b{op}[bwlq]?\s+[^\n]*\(%rax,\s*%rdx(?:,\s*[1248])?\)", body)
        if "movups" not in body or "paddd" not in body or len(lanes) != 4:
            raise AssertionError(f"missing four ordered updates in {exe.name}: {name}")


def run_indexed_updates(qq, tmp, env, run):
    cases = (("update", UPDATE, expected_update()), ("alias", ALIAS, expected_alias()), ("trap", TRAP, ""))
    for name, source, expected in cases:
        prog = tmp / f"simd_{name}.qq"
        prog.write_text(source)
        for profile, flags in (("checked", []), ("release", ["--release"])):
            for route in ("ordinary", "mir"):
                exe = tmp / f"simd_{name}_{profile}_{route}"
                receipt = exe.with_suffix(".json")
                mode = ["-g"] if route == "ordinary" else ["--mir"]
                run([qq, "build", *flags, *mode, "-t", "x86_64-linux", "--verify-output",
                     "--receipt", str(receipt), "-o", str(exe), str(prog)], env)
                verified_artifact(receipt.read_bytes(), exe, "x86_64-linux", bool(flags))
                result = run([str(exe)], env, check=False)
                status = 1 if name == "trap" else 0
                if name != "trap":
                    diagnostic_ok = not result.stderr
                elif route == "ordinary":
                    diagnostic_ok = result.stderr.startswith("qq trap 0x05 (bounds)\n  index 7 >= len 4\n")
                elif profile == "release":
                    diagnostic_ok = result.stderr == "qq trap 0x05 (bounds) at simd_trap.qq:6\n"
                else:
                    diagnostic_ok = result.stderr == "qq trap 0x05\n"
                if result.returncode != status or result.stdout != expected or not diagnostic_ok:
                    raise AssertionError(
                        f"{exe.name} returned {result.returncode}: {result.stdout!r} {result.stderr!r}"
                    )
                if name == "update" and route == "ordinary":
                    check_selection(exe, env, run)
    print("  PASS ordered indexed updates: checked and release, ordinary and MIR")
