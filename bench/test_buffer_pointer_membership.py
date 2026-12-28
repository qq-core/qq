#!/usr/bin/env python3
"""Check address and byte membership for buffer pointers across compiler backends."""

import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner
from direct_linux import TARGETS
from test_verify_programs import verify
from verify_receipts import build_probe

ROOT = Path(__file__).resolve().parents[1]
SOURCE = """import std/str

tag(p const *str.Buf,n uint) const *str.Buf uses io:
 print_u(n)
 p

view(s str,n uint) str uses io:
 print_u(n)
 s

struct Item: b str.Buf,close_mark uint
Item.close() uses alloc io:
 print_u(close_mark)
 b.close()
Item.view() str: b.as_str()
make(s str,n uint) Item[1] uses alloc: [Item{str.buf_from(s),n}]

mut global_hit=if true:
 a=str.Buf{}
 b=str.Buf{}
 &a in (&b,"different")
else: false

main() uses alloc io state:
 a=str.buf_from("abc")
 b=str.buf_from("abc")
 c=str.buf_from("other")
 p=&a
 q=&b
 r=&c
 same=p
 print_u((p==q) as uint)
 print_u((p in (q,q)) as uint)
 print_u((p in (q,same)) as uint)
 print_u((tag(p,10) in (tag(q,11),tag(p,12),tag(r,13))) as uint)
 print_u((p in ("other","abc")) as uint)
 print_u((p in ("other",str.buf_from("abc"))) as uint)
 print_u((p in ("other","different")) as uint)
 print_u((tag(p,20) in (tag(q,21),view("abc",22),tag(p,23))) as uint)
 print_u((tag(p,30) in (view("other",31),tag(q,32))) as uint)
 print_u((tag(p,40) in (tag(q,41),make("other",42)[0].view(),tag(p,43))) as uint)
 print_u((tag(p,50) in (tag(p,51),make("abc",52)[0].view(),tag(q,53))) as uint)
 print_u((tag(p,60) in (tag(q,61),make("abc",62)[0].view(),view("other",63))) as uint)
 nested=tag(p,70) in (
  if tag(p,71) in (tag(q,72),view("abc",73)): tag(q,74) else: tag(p,75),
  view("other",76),
  tag(p,77))
 print_u(nested as uint)
 print_u(global_hit as uint)
"""
EXPECTED = (
    b"0\n0\n1\n10\n11\n12\n1\n1\n1\n0\n"
    b"20\n21\n22\n1\n30\n31\n32\n0\n"
    b"40\n41\n42\n43\n1\n50\n51\n1\n60\n61\n62\n1\n"
    b"70\n71\n72\n73\n74\n76\n77\n1\n0\n"
)


def commands(stage0, selfhost, wasmtime, cc, source, out, probe, release):
    flags = ("--release",) if release else ()
    for label, qq in (("stage0", stage0), ("selfhost", selfhost)):
        yield f"{label}-interp", [qq, "run", *flags, "-t", "interp", source]
        c_file, binary = out / f"{label}.c", out / label
        subprocess.run([qq, "build", *flags, "-t", "c11", "-o", c_file, source],
                       cwd=ROOT, check=True, timeout=30)
        subprocess.run([cc, "-std=c11", "-O2", c_file, "-lm", "-pthread", "-o", binary],
                       cwd=ROOT, check=True, timeout=30)
        yield f"{label}-c11", [binary]

    for target in (*TARGETS, "wasm32-wasi"):
        if target == "wasm32-wasi" and not wasmtime:
            print("SKIP WASI execution requires Wasmtime", flush=True)
            continue
        runner = (wasmtime, "run") if target == "wasm32-wasi" else direct_runner(target, ROOT)
        if runner is None:
            raise ValueError(f"no runtime for {target}")
        binary = out / target
        verify(selfhost, source, target, output=binary, probe=probe, release=release)
        yield target, [*runner, binary]

    for target in ("wasm32", "web"):
        yield f"{target}-node", [selfhost, "run", *flags, "-t", target, source]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    parser.add_argument("--wasmtime", default=shutil.which("wasmtime"))
    args = parser.parse_args()
    stage0, selfhost = args.stage0.resolve(), args.selfhost.resolve()
    if stage0.samefile(selfhost):
        parser.error("pass distinct Stage 0 and Selfhost compilers")
    cc = shutil.which("clang") or shutil.which("cc")
    if not cc or not shutil.which("node"):
        parser.error("a C compiler and Node.js are required")
    os.environ.update(QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="qq-buffer-membership-") as folder:
        temp = Path(folder)
        source = temp / "membership.qq"
        source.write_text(SOURCE, encoding="utf-8")
        probe = build_probe(selfhost, ROOT, temp, os.environ)
        for profile, release in (("dev", False), ("release", True)):
            out = temp / profile
            out.mkdir()
            for target, cmd in commands(stage0, selfhost, args.wasmtime, cc, source, out, probe, release):
                proc = subprocess.run(cmd, cwd=ROOT, capture_output=True, timeout=30)
                actual = proc.returncode, proc.stdout, proc.stderr
                total += 1
                if actual == (0, EXPECTED, b""):
                    passed += 1
                    print(f"PASS {profile} {target}", flush=True)
                else:
                    print(f"FAIL {profile} {target} {actual!r}", flush=True)
    print(f"{passed}/{total} buffer pointer membership checks passed", flush=True)
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
