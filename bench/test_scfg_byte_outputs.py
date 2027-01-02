#!/usr/bin/env python3
"""Check which loans survive writes to local arrays and incoming byte slices."""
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


def incoming_windows():
    step = "_=bytes.copy_slice(out[i..],data[i..i+1])"
    loop = "write(data str,out bytes):\n for i..data.len: " + step + "\n"
    direct = "import std/bytes\n" + loop
    yield "incoming", direct, []
    named = "_=bytes.copy_slice(src=data[i..i+1],dst=out[i..])"
    yield "named_slice", direct.replace("out bytes", "out []byte").replace(step, named), []
    relay = "relay(dst bytes,src const []byte) uint: bytes.copy_slice(dst,src)\n"
    yield "forwarded", "import std/bytes\n" + relay + loop.replace("bytes.copy_slice", "relay"), []
    saved = direct.replace(" for i", " saved=data[..]\n for i").replace(",data[", ",saved[")
    yield "saved", saved, []
    yield "same_backing", direct.replace(",data[", ",out["), [("E132", 3, 21)]
    rebound = saved.replace(": _=", ":\n  _=") + "  saved=out[..] as str\n"
    yield "back_edge", rebound, [("E132", 5, 5)]
    addressed = direct.replace("data str", "data bytes").replace(" for i", " ptr=&out\n for i")
    yield "redirect", addressed.replace(": _=", ":\n  _=") + "  *ptr=data\n", [("E130", 5, 22), ("E132", 5, 5)]
    reset = "reset(dst bytes) uint:\n dst[0]=1\n 0\n"
    bound = named.replace("out[i..]", "out[reset(out)..]")
    yield "bound_write", "import std/bytes\n" + reset + loop.replace(step, bound), [("E132", 6, 59)]
    caller = "main():\n buf byte[8]\n"
    yield "named_overlap", direct + caller + " write(out=buf[2..],data=buf[..4] as str)\n", [("E132", 6, 2)]
    call = " f fn(str,bytes)=write\n f(buf[..4] as str,buf[2..])\n"
    yield "indirect_overlap", direct + caller + call, [("E132", 7, 2)]


def local_windows():
    source = """import std/bytes
test "copy two windows":
 data byte[8]
 out byte[8]
 out[0]=1
 _=bytes.copy_slice(out[..],data[..] as str)
 _=bytes.copy_slice(src=data[1..],dst=out[..5])
"""
    yield "local_windows", source, []
    saved = source.replace(" _=bytes.copy_slice(src", " saved=out[..] as str\n _=bytes.copy_slice(src")
    yield "used_after_copy", saved + " _=saved[0]\n", [("E130", 9, 4)]
    yield "same_window", source.replace("src=data", "src=out"), [("E132", 7, 4)]


def saved_text():
    source = """import std/bytes
main():
 data byte[8]
 saved=data[2..6] as str
 bytes.fill(data[..],1)
 _=saved[0]
"""
    yield "saved_text", source, [("E130", 6, 4)]
    yield "beside_text", source.replace("fill(data[..]", "fill(data[..2]"), []
    yield "other_text", source.replace(" saved=data", " other byte[8]\n saved=other"), []


def forward_windows():
    source = """import std/bytes
write(src const []byte,dst bytes) uint: bytes.copy_slice(dst,src)
main():
 data byte[8]
 out byte[8]
 out[0]=1
 for i..4: _=write(data[i..i+1],out[i..i+1])
"""
    yield "reverse_loop", source, []
    named = source.replace("write(data[i..i+1],out[i..i+1])", "write(dst=out[i..i+1],src=data[i..i+1])")
    yield "reverse_named", named, []
    yield "reverse_overlap", named.replace("src=data", "src=out"), [("E132", 7, 14)]
    forward = named.replace("src const []byte,dst bytes", "dst bytes,src const []byte")
    yield "forward_loop", forward, []


def void_windows():
    source = """import std/bytes: copy_slice

transfer(data str,out []byte):
 _=copy_slice(out,data)

test "repeat":
 source byte[12]
 sink byte[12]
 transfer(out=sink[..4],data=source[1..5] as str)
 transfer(out=sink[..4],data=source[1..5] as str)
"""
    yield "repeat_text", source, []
    overlap = source.replace(" sink byte[12]\n", "").replace("sink[..4]", "source[..4]")
    yield "repeat_overlap", overlap, [("E132", 8, 2), ("E132", 9, 2)]


def cases():
    yield from incoming_windows()
    yield from saved_text()
    yield from local_windows()
    yield from forward_windows()
    yield from void_windows()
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
    yield "reader_helper_views", """import std/bytes

type ArchErr = badarch

_read_lp_str(r *bytes.Reader) str!ArchErr:
 n = r.u16_le() !_: fail badarch
 s = r.take_str(n as uint) !_: fail badarch
 s

parse(raw const []byte) uint!ArchErr:
 r = bytes.reader(raw)
 a = _read_lp_str(&r)?
 b = _read_lp_str(&r)?
 a.len + b.len

main():
 data = "\\x02\\x00ab\\x02\\x00cd"
 _ = parse(data as const []byte) !_: {}
""", []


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
