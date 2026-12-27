#!/usr/bin/env python3
"""Check AArch64 constant-index loads and stores at scaled address boundaries."""
import argparse
from pathlib import Path
import os
import re
import shutil
import subprocess
import tempfile

from direct_host import direct_runner
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
TARGET = "aarch64-linux"
CASES = (
    (
        "widths",
        r"""import std/io

probe8() uint:
 values byte[16]
 for j..values.len: values[j] = j as byte
 total = 0
 for i..13: total += values[i + 3] as uint
 total

probe16() uint:
 values u16[16]
 for j..values.len: values[j] = j as u16
 total = 0
 for i..13: total += values[3 + i] as uint
 total

probe32() uint:
 values u32[16]
 for j..values.len: values[j] = j as u32
 total = 0
 for i..13: total += values[i + 3] as uint
 total

probe64() uint:
 values uint[16]
 for j..values.len: values[j] = j
 total = 0
 for i..13: total += values[3 + i]
 total

main() uses io alloc:
 io.println(f"{probe8() + probe16() + probe32() + probe64()}")
""",
        "468\n",
    ),
    (
        "scaled_boundaries",
        r"""import std/io

probe_i8_4063(limit uint) int:
 values i8[4064]
 for j..values.len: values[j] = (-3) as i8
 total int = 0
 for i..limit: total += values[i + (4063 as uint)] as int
 total

probe_i8_4064(limit uint) int:
 values i8[4065]
 for j..values.len: values[j] = (-3) as i8
 total int = 0
 for i..limit: total += values[(4064 as uint) + i] as int
 total

probe_i8_4065(limit uint) int:
 values i8[4066]
 for j..values.len: values[j] = (-3) as i8
 total int = 0
 for i..limit: total += values[i + (4065 as uint)] as int
 total

probe_i16_2031(limit uint) int:
 values i16[2032]
 for j..values.len: values[j] = (-3) as i16
 total int = 0
 for i..limit: total += values[i + (2031 as uint)] as int
 total

probe_i16_2032(limit uint) int:
 values i16[2033]
 for j..values.len: values[j] = (-3) as i16
 total int = 0
 for i..limit: total += values[(2032 as uint) + i] as int
 total

probe_i16_2033(limit uint) int:
 values i16[2034]
 for j..values.len: values[j] = (-3) as i16
 total int = 0
 for i..limit: total += values[i + (2033 as uint)] as int
 total

probe_i32_1015(limit uint) int:
 values i32[1016]
 for j..values.len: values[j] = (-3) as i32
 total int = 0
 for i..limit: total += values[i + (1015 as uint)] as int
 total

probe_i32_1016(limit uint) int:
 values i32[1017]
 for j..values.len: values[j] = (-3) as i32
 total int = 0
 for i..limit: total += values[(1016 as uint) + i] as int
 total

probe_i32_1017(limit uint) int:
 values i32[1018]
 for j..values.len: values[j] = (-3) as i32
 total int = 0
 for i..limit: total += values[i + (1017 as uint)] as int
 total

probe_i64_507(limit uint) int:
 values i64[508]
 for j..values.len: values[j] = (-3) as i64
 total int = 0
 for i..limit: total += values[i + (507 as uint)] as int
 total

probe_i64_508(limit uint) int:
 values i64[509]
 for j..values.len: values[j] = (-3) as i64
 total int = 0
 for i..limit: total += values[(508 as uint) + i] as int
 total

probe_i64_509(limit uint) int:
 values i64[510]
 for j..values.len: values[j] = (-3) as i64
 total int = 0
 for i..limit: total += values[i + (509 as uint)] as int
 total

main() uses io alloc:
 total int = 0
 total += probe_i8_4063(1)
 total += probe_i8_4064(1)
 total += probe_i8_4065(1)
 total += probe_i16_2031(1)
 total += probe_i16_2032(1)
 total += probe_i16_2033(1)
 total += probe_i32_1015(1)
 total += probe_i32_1016(1)
 total += probe_i32_1017(1)
 total += probe_i64_507(1)
 total += probe_i64_508(1)
 total += probe_i64_509(1)
 io.println(f"{total}")
""",
        "-36\n",
    ),
    (
        "wrapped_pair_index",
        r"""pair(p *uint,x,y,z byte,u,v uint) uint uses mem:
 a=p[(x+y)+(1 as uint)]
 b=p[(x+y)+(2 as uint)]
 p[(z<<1)+(1 as uint)]=u
 p[(z<<1)+(2 as uint)]=v
 a*1000+b+(x as uint)+(y as uint)

main() uses io mem:
 values uint[260]
 for i..260: values[i]=i
 k=args_len()
 print_u(pair(values.ptr,255,k as byte,(127+k) as byte,91,92))
 print_u(values[1])
 print_u(values[2])
 print_u(values[257])
 print_u(values[258])
""",
        "1258\n91\n92\n257\n258\n",
    ),
    (
        "array_frame_edges",
        r"""import std/io

probe_before() uint:
 a uint[511]
 for j..511: a[j] = j + 100
 for i..2: a[i + (509 as uint)] += 7
 s = 0
 for i..2: s += a[i + (509 as uint)]
 s

probe_at() uint:
 a uint[512]
 for j..512: a[j] = j + 200
 for i..2: a[(510 as uint) + i] += 11
 s = 0
 for i..2: s += a[(510 as uint) + i]
 s

probe_after() uint:
 a uint[513]
 for j..513: a[j] = j + 300
 for i..2: a[i + (511 as uint)] += 13
 s = 0
 for i..2: s += a[i + (511 as uint)]
 s

main() uses io alloc:
 io.println(f"{probe_before()}:{probe_at()}:{probe_after()}")
""",
        "1233:1443:1649\n",
    ),
    (
        "scaled_oob_boundary",
        r"""import std/io

main() uses io alloc:
 values byte[4065]
 for j..values.len: values[j] = j as byte
 total uint = 0
 for i..2: total += values[i + (4064 as uint)] as uint
 io.println(f"{total}")
""",
        None,
    ),
)


def run(args: list[str], env: dict[str, str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(args, cwd=ROOT, env=env, capture_output=True, text=True, timeout=60)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    runner = direct_runner(TARGET, ROOT)
    if runner is None:
        parser.error("requires AArch64 Linux or qemu-aarch64")
    qq = str(args.qq.resolve())
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory(prefix="qq_a64_index_fold_") as temp:
        root = Path(temp)
        for name, source, expected in CASES:
            src = root / f"{name}.qq"
            exe = root / name
            src.write_text(source, encoding="utf-8")
            interp = run([qq, "run", "-t", "interp", str(src)], env)
            if expected is not None:
                assert interp.returncode == 0, (name, interp.stderr)
                assert interp.stdout == expected, (name, interp.stdout, expected)
            # Debug tracing emits each statement individually and bypasses paired indexing.
            modes = ((), ("--release",)) if name == "wrapped_pair_index" else (("--release", "-g"),)
            for flags in modes:
                build = run([qq, "build", *flags, "-t", TARGET, "--verify-output",
                             "-o", str(exe), str(src)], env)
                assert build.returncode == 0, (name, build.stdout, build.stderr)
                direct = subprocess.run([*runner, str(exe)], cwd=ROOT, env=env,
                                        capture_output=True, text=True, timeout=10)
                if expected is None:
                    assert interp.returncode != 0 and "bounds" in interp.stderr.lower(), (
                        name, interp.returncode, interp.stdout, interp.stderr)
                    assert direct.returncode != 0 and "0x05 (bounds)" in direct.stderr, (
                        name, direct.returncode, direct.stdout, direct.stderr)
                    assert "index 4065 >= len 4065" in direct.stderr, (name, direct.stderr)
                    continue
                assert direct.returncode == 0, (name, direct.stdout, direct.stderr)
                assert direct.stdout == interp.stdout, (name, flags, direct.stdout, interp.stdout)
            if name == "array_frame_edges":
                tool = shutil.which("aarch64-linux-gnu-objdump") or _objdump_cmd()
                option = "--disassemble-symbols" if Path(tool).name.startswith("llvm-objdump") else "--disassemble"
                assembly = subprocess.check_output([tool, "-d", f"{option}=probe_at", str(exe)],
                                                   cwd=ROOT, text=True)
                # The load loop should not materialize another #510 index after the store loop.
                adds = re.findall(r"\badd\s+\w+,\s*\w+,\s*#(?:0x1fe|510)\b", assembly)
                if len(adds) > 1:
                    raise AssertionError(f"expected at most one indexed #510 add in probe_at, found {len(adds)}")
                if not re.search(r"\bldr\s+\w+,\s*\[[^\]]+,\s*\w+,\s*lsl #3\]", assembly):
                    raise AssertionError(f"probe_at has no scaled register-indexed load:\n{assembly}")
    print("PASS AArch64 scaled constant-index loads and stores match interpreter across widths and frame boundaries")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
