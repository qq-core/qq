#!/usr/bin/env python3
"""Check which loans survive a call writing into a local byte array."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from scfg_test_args import parse_compilers
    from test_scfg_cutover_gate import ROOT, check


COPY = """import std/bytes: copy_slice
main():
 src byte[1]
 dst byte[1]
 _=copy_slice(dst[..],src[..])
 src[0]=1
 _=dst[0]
"""
REPEAT = """import std/bytes: copy_slice
fill(src,dst bytes):
 src[0]=1
 _=copy_slice(dst,src)
main():
 src byte[1]
 dst byte[1]
 fill(src[..],dst[..])
 fill(src[..],dst[..])
"""
BUFFER = """import std/str
import std/bytes: copy_slice
take(p *str.Buf,dst bytes) uses alloc:
 p.push_byte(1)
 _=copy_slice(dst,p.as_str())
main() uses alloc:
 use p=str.buf_new()
 dst byte[2]
 take(&p,dst[..])
 take(&p,dst[..])
"""


def cases():
    args = "src[..],dst[..]"
    yield "copy", COPY, []
    yield "named", COPY.replace("dst[..],src[..]", "src=src[..],dst=dst[..]"), []
    yield "repeat", REPEAT, []
    yield "forward", REPEAT.replace("main():", "more(d,s bytes): fill(s,d)\nmain():").replace(
        f"fill({args})", "more(dst[..],src[..])"), []
    third = REPEAT.replace("fill(src,dst", "fill(n uint,src,dst").replace("src[0]=1", "src[0]=n as byte")
    yield "third", third.replace(f"fill({args})", f"fill(1,{args})"), []
    yield "loop", REPEAT.replace(f" fill({args})\n fill({args})", f" for _..2: fill({args})"), []
    yield "buffer", BUFFER, []
    prior = BUFFER.replace(" take(&p,dst[..])\n take", " take(&p,dst[..])\n v=p.as_str()\n take")
    yield "prior", prior + " _=v.len\n", [("E130", 12, 4)]
    yield "alias", REPEAT.replace(args, "src[..],src[..]"), [("E132", 8, 2), ("E132", 9, 2)]
    yield "overlap", COPY.replace("dst[..],src[..]", "dst[..],dst[..]"), [("E132", 5, 4)]
    yield "pointer", COPY.replace(" _=dst[0]", " saved=&dst[0]\n _=*saved"), [("E130", 7, 9)]
    yield "memory", COPY.replace("main():", "main() uses mem:"), [("E130", 7, 4)]
    yield "saved", COPY.replace(" _=dst[0]", " saved=dst[..]\n _=saved[0]"), [("E130", 7, 8)]
    bound = REPEAT.replace("main():", "zero(b bytes) uint: b.len-1\nmain():")
    yield "bound", bound.replace("dst[..]", "dst[zero(dst[..])..]"), [("E132", 10, 2)]
    retain = REPEAT.replace("fill(src,dst bytes):", "struct R: v bytes\nfill(r *R,src,dst bytes):\n r.v=dst")
    yield "retain", retain.replace("main():", "main():\n r R").replace("fill(src[..]", "fill(&r,src[..]"), [
        ("E132", 12, 2)]
    yield "observe", REPEAT.replace(" _=copy_slice", " _=dst[0]\n _=copy_slice"), [("E132", 10, 2)]
    yield "escape", COPY.replace("main():", "get() bytes:").replace(" _=dst[0]", " dst[..]"), [
        ("E130", 7, 2), ("E122", 2, 1)]


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="byte_outputs_", dir=ROOT / "target") as folder:
        for total, (name, source, sites) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            results = [check(binary, path) for binary in binaries]
            if results[0][:2] == (Counter(sites), 0) and all(r == results[0] for r in results):
                passed += 1
            else:
                print("FAIL", name, [r[:2] for r in results], "expected", sites)
    print(f"Byte outputs passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
