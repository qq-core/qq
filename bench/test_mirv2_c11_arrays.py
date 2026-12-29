#!/usr/bin/env python3
"""Compare strict MIR C11 fixed arrays with ordinary C11."""
import argparse
from pathlib import Path
import re
from tempfile import TemporaryDirectory

from test_mirv2_c11 import REJECT, call, require_ok
from test_shared_mir import ROOT


def array_cases():
    yield "array_record_copy", """struct Box: cells i16[3], ready bool

pick(index i8) int:
 original=Box{cells=[2,4,8] ready=true}
 saved=original.cells
 original.cells[index]+=9
 other i16[3]
 other=original.cells
 assert(saved[index]==4&&original.ready)
 (other[index] as int)+(saved[2] as int)

main() int: pick(1)
""", 21, 2, None, None
    indexed = """read(i i8) int:
 a int[257]
 a[1]=31
 a[255]=73
 {operation}

main() int: read({index})
"""
    yield "array_signed_in_range", indexed.format(operation="a[i]", index=1), 31, 2, None, None
    yield "array_signed_load", indexed.format(operation="a[i]", index=-1), 1, 2, None, 5
    yield "array_signed_store", indexed.format(operation="a[i]=99\n a[255]", index=-1), 1, 2, None, 5
    fallible = """index(i i8,ok bool) i8!bad_index:
 if !ok: fail bad_index
 i

rhs(ok bool) int!missing:
 if !ok: fail missing
 5

run(i i8,index_ok,rhs_ok bool) int!bad_index|missing:
 a int[2]=[5,11]
 a[index(i,index_ok)?]+=rhs(rhs_ok)?
 a[0]+a[1]

main() int!bad_index|missing: run({index},{index_ok},{rhs_ok})?
"""
    for name, index, index_ok, rhs_ok, status, tag, trap in (
        ("success", 1, "true", "true", 21, None, None),
        ("index_failure", 2, "false", "false", 1, "bad_index", None),
        ("bounds_first", 2, "true", "false", 1, None, 5),
        ("rhs_failure", 1, "true", "false", 1, "missing", None),
    ):
        body = fallible.format(index=index, index_ok=index_ok, rhs_ok=rhs_ok)
        yield f"array_{name}", body, status, 4, tag, trap
    yield "array_match_join", """index(i byte) byte: i

choose(k uint) int!missing:
 if k==0: fail missing
 5

run(i byte,k uint) int!missing:
 a int[257]
 a[255]=73
 a[index(i)]+=match k {1: 5 _: choose(k)?}
 a[255]

main() int!missing: run(255,1)?
""", 78, 4, None, None


def execute(qq, cc, work, source, flags, bodies):
    mode = "ordinary" if bodies is None else "mir"
    output = work / f"{source.stem}.{mode}.c"
    binary = output.with_suffix("")
    extra = () if bodies is None else ("--mir", "--timings")
    built = require_ok(qq, "build", *flags, *extra, "-t", "c11", "-o", output, source)
    markers = re.findall(r"^/\* MirV2 \*/$", output.read_text(encoding="utf-8"), re.M)
    timing = re.findall(rb"^mir: (\d+) functions$", built.stderr, re.M)
    expected = [] if bodies is None else [str(bodies).encode()]
    if timing != expected or len(markers) != (bodies or 0):
        raise ValueError(f"{source.name} {mode} has {len(markers)} verified bodies and timing {timing}")
    require_ok(cc, "-std=c11", "-O2", "-pedantic-errors", "-fsanitize=undefined",
               "-fno-sanitize-recover=all", output, "-lm", "-pthread", "-o", binary)
    result = call(binary)
    return result.returncode, result.stdout, result.stderr


def check_arrays(qq, cc, work, flags):
    for name, text, status, bodies, tag, trap in array_cases():
        source = work / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        ordinary = execute(qq, cc, work, source, flags, None)
        mir = execute(qq, cc, work, source, flags, bodies)
        if ordinary != mir or mir[:2] != (status, b""):
            raise ValueError(f"{name} expected status {status}, ordinary={ordinary!r}, MIR={mir!r}")
        if trap is not None:
            prefix = rf"qq trap 0x0*{trap:x}\b".encode()
            if not re.match(prefix, mir[2]):
                raise ValueError(f"{name} expected bounds trap, got {mir[2]!r}")
        else:
            expected = b"" if tag is None else f"qq error: {tag}\n".encode()
            if mir[2] != expected:
                raise ValueError(f"{name} expected stderr {expected!r}, got {mir[2]!r}")


def check_declines(qq, work, flags):
    samples = {
        "slice": "main() int:\n a int[2]=[5,11]\n window=a[..]\n window[1]\n",
        "nested": "main() int:\n a int[2][3]\n a[1][0]\n",
    }
    output, receipt = work / "existing.c", work / "existing.json"
    for name, text in samples.items():
        source = work / f"{name}.qq"
        source.write_text(text, encoding="utf-8")
        require_ok(qq, "build", *flags, "-t", "c11", "-o", work / "ordinary.c", source)
        output.write_bytes(b"original output\n")
        receipt.write_bytes(b"original receipt\n")
        declined = call(qq, "build", *flags, "--mir", "--timings", "-t", "c11", "-o", output,
                        "--receipt", receipt, source)
        intact = output.read_bytes() == b"original output\n" and receipt.read_bytes() == b"original receipt\n"
        if declined.returncode != 1 or REJECT.encode() not in declined.stderr or not intact:
            raise ValueError(f"{name} strict C11 did not decline cleanly: {declined.stderr!r}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--cc", default="clang")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq_mirv2_c11_arrays_") as name:
        work = Path(name)
        for flags in ((), ("--release",)):
            check_arrays(args.qq.resolve(), args.cc, work, flags)
            check_declines(args.qq.resolve(), work, flags)
    print("Strict MIR C11 fixed arrays agree with ordinary C11 in checked and release builds")


if __name__ == "__main__":
    main()
