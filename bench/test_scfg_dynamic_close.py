#!/usr/bin/env python3
"""Check indexed cleanup through arrays, slices and vectors."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import ROOT, invoke
from scfg_test_args import parse_compilers


HEADER = """struct Owner: n uint
Owner.close(): n=0
f(i uint):
 x=Owner{1}; y=Owner{2}
"""
AMBIGUOUS = "ambiguous cleanup target, close each owner in its own branch"
CLOSED = "use of closed/freed value"
CLOSED_X = "use of closed/freed variable 'x'"


def check(binaries, folder, name, body, message="", header=HEADER, code="E123"):
    source = header + body
    expected = [(code, line, text.index("@") + 1, message)
                for line, text in enumerate(source.splitlines(), 1) if "@" in text]
    source = source.replace("@", "")
    path = (folder / "main.qq").resolve()
    path.write_text(source, encoding="utf-8")
    case = Case(name, "temporal", "check", "err:E123" if expected else "pass", source)
    markers = []
    for binary in binaries:
        rows, marker, status = invoke(binary, case, "main.qq", folder, ROOT, (), 120, True)
        actual = [(d["code"], d["line"], d["col"], d["msg"]) for d in rows]
        if any((folder / row["file"]).resolve() != path for row in rows):
            raise AssertionError((binary, name, "diagnostic outside fixture", rows))
        if actual != expected:
            raise AssertionError((binary, name, actual, expected))
        if not marker["frontend_ok"] or status != int(bool(expected)):
            raise AssertionError((binary, name, marker, status))
        markers.append(marker)
    if len(markers) == 2 and markers[0] != markers[1]:
        raise AssertionError((name, markers))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser, defaults=(ROOT / "target/release/qqc", ROOT / "bin/qq"))
    cases = (
        ("distinct", " p=[&x,&y]\n @p[i].close()\n", AMBIGUOUS),
        ("single", " p=[&x]\n p[i].close()\n _=@x.n\n", CLOSED),
        ("literal", " p=[&x,&y]\n p[0].close()\n _=y.n\n", ""),
        ("overwritten", " p=[&x,&y]\n p[1]=p[0]\n p[i].close()\n", ""),
        ("copied_after_overwrite", " p=[&x,&y]\n p[1]=p[0]\n q=p\n q[i].close()\n", ""),
        ("fixed_rebind", " p=[&y]\n p[0]=&x\n p[0].close()\n _=@x.n\n", CLOSED_X),
        ("fixed_slice", " p=[&x]\n s=p[..]\n s[0].close()\n _=@x.n\n", CLOSED_X),
        ("fixed_slice_offset", " p=[&y,&x]\n s=p[1..]\n s[0].close()\n _=@x.n\n", CLOSED_X),
        ("fixed_slice_copy", " p=[&y,&x]\n s=p[1..]\n t=s\n t[0].close()\n _=@x.n\n", CLOSED_X),
        ("fixed_slice_write", " p=[&y]\n s=p[..]\n s[0]=&x\n s[0].close()\n _=@x.n\n", CLOSED_X),
        ("fixed_slice_sibling", " p=[&y,&x]\n s=p[1..]\n s[0].close()\n _=y.n\n", ""),
        ("fixed_slice_alias_write", " p=[&y,&x]\n s=p[1..]\n t=s\n t[0]=&y\n s[0].close()\n _=x.n\n", ""),
        ("fixed_other_slice_write", " p=[&y,&x]\n s=p[1..]\n t=p[..]\n t[1]=&y\n s[0].close()\n _=x.n\n", ""),
        ("fixed_descriptor_rebind", " p=[&x,&y]\n s=p[..1]\n t=s\n s=p[1..]\n t[0].close()\n _=y.n\n", ""),
        ("fixed_slice_join", " z=Owner{3}\n p=[&y,&x]\n s=if i==0: p[1..] else: p[..1]\n s[0].close()\n _=z.n\n", ""),
    )
    pointers = "import std/vec\n" + HEADER.replace("f(i uint):", "f(i uint) uses alloc:")
    pointers += " v=vec.new<*Owner>()\n v.push(&x)\n v.push(&y)\n"
    vector_cases = (
        ("selected_first", " v[0].close()\n _=@x.n\n", CLOSED_X),
        ("selected_last", " v[1].close()\n _=@y.n\n", "use of closed/freed variable 'y'"),
        ("unknown_position", " @v[i].close()\n", AMBIGUOUS),
        ("other_slot", " v[1].close()\n _=x.n\n", ""),
    )
    writer_header = HEADER.replace(
        "f(i uint):", "struct SlotUpdate: slot []*Owner, next *Owner\nSlotUpdate.close(): slot[0]=next\nf(i uint):"
    )
    slice_header = """import std/str
inspect() uint uses alloc:
 left=str.buf_from("a")
 right=str.buf_from("b")
"""
    closed_view = "use of view after owner was closed"
    positions = " items=[&left,&right]\n tail=items[1..]\n"
    observe = " text=right.as_str()\n"
    finish = " tail[0].close()\n @text.len\n"
    slice_cases = [
        ("slice before borrow", positions + observe + finish, closed_view),
        ("borrow before slice", observe + positions + finish, closed_view),
        ("unchanged sibling", positions + " text=left.as_str()\n tail[0].close()\n text.len\n"),
    ]
    with tempfile.TemporaryDirectory(prefix="scfg_dynamic_close_") as folder:
        for case in cases:
            check(binaries, Path(folder), *case)
        for case in vector_cases:
            check(binaries, Path(folder), *case, header=pointers)
        check(binaries, Path(folder), "implicit_close_write",
              " p=[&x]\n s=p[..]\n _=SlotUpdate{s,&y}\n s[0].close()\n _=x.n\n", header=writer_header)
        for case in slice_cases:
            check(binaries[-1:], Path(folder), *case, header=slice_header, code="E130")
    print(f"Indexed close passed for {len(cases) + len(vector_cases) + len(slice_cases) + 1} {mode} cases")


if __name__ == "__main__":
    main()
