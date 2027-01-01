#!/usr/bin/env python3
"""Check capture identity and storage loans at closure creation."""
import argparse
from pathlib import Path
import tempfile

from safety_cfg_parity import ROOT, compare, run
from cases import Case
from scfg_test_args import matching_results
from test_scfg_invocation_loans import inspect


def cases():
    # The member is reached through the implicit receiver, even without other captures.
    for target in ("self.data", "other"):
        yield "receiver", f'''import std/str
struct Box: data str.Buf
Box.f() uint uses alloc:
 other=str.buf_new()
 cb=|| self.data.len
 {target}.push("!")
 cb()
''', target != "other"
    # The enclosing closure first captures a different variable. The inner slot
    # number cannot identify the borrowed variable in the enclosing frame.
    for target in ("b", "a"):
        yield "nested", f'''import std/str
f() uint uses alloc:
 a=str.buf_new()
 b=str.buf_new()
 outer=|| {{
  _=a.len
  cb=|| b.len
  {target}.push("!")
  cb()
 }}
 outer()
''', target != "a"


def storage():
    # A field may have changed after the closure source was addressed.
    initial = 'row=Pair{a.as_str(),""}'
    replace = 'row=Pair{b.as_str(),""}\n p=&row\n row.left=a.as_str()'
    for label, setup, read in (
        ("literal", initial, "row.left"),
        ("selected", "row=Pair{a.as_str(),b.as_str()}", "row.left"),
        ("prior_read",
         'row=Pair{a.as_str(),b.as_str()}\n _=row.left.len\n z=str.buf_from("z")\n z.push("!")', "row.left"),
        ("assignment", 'row=Pair{"",""}\n row.left=a.as_str()', "row.left"),
        ("address", initial + "\n p=&row", "p.left"),
        ("replacement", replace, "p.left"),
        ("replaced_local", 'row=Pair{b.as_str(),""}\n row.left=a.as_str()', "row.left"),
        ("two_loads", "row=Pair{a.as_str(),b.as_str()}\n p=&row\n pp=&p", "(*pp).left"),
        # Only the address of the left field is captured here.
        ("field", "row=Pair{a.as_str(),b.as_str()}\n p=&row.left", "(*p)"),
    ):
        for target in ("a", "b"):
            yield f"{label}_{target}", f"""import std/str
struct Pair: left,right str
f() uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 {setup}
 cb=|| {read}.len
 {target}.push("!")
 cb()
""", target == "a"

    # Either pointer can supply the copied record. The unrelated owner stays usable.
    for target in ("a", "b", "z"):
        yield "branch_" + target, f"""import std/str
struct Pair: left,right str
f(c bool) uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 z=str.buf_from("z")
 one=Pair{{"",""}}
 two=Pair{{"",""}}
 one.left=a.as_str()
 two.left=b.as_str()
 p=if c: &one else: &two
 saved=*p
 cb=|| saved.left.len
 {target}.push("!")
 cb()
""", target != "z"

    # Both arms share a backing, but only the helper places it on the left.
    literal, call = 'Pair{"",text}', "make(text)"
    for label, yes, no in (("literal", literal, call), ("helper", call, literal)):
        yield "merge_" + label, f"""import std/str
struct Pair: left,right str
make(s str) Pair: Pair{{s,""}}
f(c bool) uint uses alloc:
 a=str.buf_from("a")
 text=a.as_str()
 row=if c: {yes} else: {no}
 cb=|| row.left.len
 a.push("!")
 cb()
""", True

    # Copying a subrecord can leave seven field steps below the new root.
    for name, access in (("selected", "deep.v.v.v.v.v.v"), ("other", "other")):
        yield "deep_" + name, """import std/str
struct L1: v str
struct L2: v L1
struct L3: v L2
struct L4: v L3
struct L5: v L4
struct L6: v L5
struct Pair: deep L6,other str
struct Box: row Pair
f() uint uses alloc:
 a=str.buf_from("a")
 box=Box{Pair{L6{L5{L4{L3{L2{L1{""}}}}}},""}}
 box.row.deep.v.v.v.v.v.v=a.as_str()
 saved=box.row
 cb=|| saved.""" + access + """.len
 a.push("!")
 cb()
""", name == "selected"

    # An assignment replaces the current handle and leaves an earlier copy alone.
    for handle in ("saved", "current"):
        yield handle, f"""import std/str
struct Pair: left,right str
f() uint uses alloc:
 a=str.buf_from("a")
 b=str.buf_from("b")
 row=Pair{{a.as_str(),b.as_str()}}
 current=|| row.left.len
 saved=current
 current=|| row.right.len
 a.push("!")
 {handle}()
""", handle == "saved"


def check_storage(binaries, tmp):
    for name, source, stale in storage():
        case = Case(name, "ownership", "check", "err:E130" if stale else "pass", source)
        (Path(tmp) / case.src_rel).write_text(source)
        lines = source.splitlines()
        primary = len(lines)
        expected = []
        if stale:
            view = lines[-2].strip().split(".")[0] + ".as_str()"
            origin = next((i, line.index(view) + 1) for i, line in enumerate(lines, 1) if view in line)
            expected = [("E130", (primary, 2), origin, (primary - 1, 2))]
        reports = []
        for binary in binaries:
            sites, rows, _ = inspect(binary, tmp, case)
            if sites != expected:
                raise AssertionError((name, binary, sites, expected))
            reports.append(rows)
        if not matching_results(reports):
            raise AssertionError((name, reports))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = (args.stage0.resolve(), args.selfhost.resolve())
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_captures_", dir=ROOT / "target") as tmp:
        check_storage(binaries, tmp)
        for name, source, stale in cases():
            (Path(tmp) / "main.qq").write_text(source)
            pair = [run(binary, "main.qq", not stale, cwd=tmp)[0] for binary in binaries]
            compare(*pair)
            actual = [(d["code"], d["origin"]["line"], d["invalidation"]["line"], d["primary"]["line"])
                      for d in pair[0]["findings"]]
            start = next(i for i, line in enumerate(source.splitlines(), 1) if "cb=||" in line)
            expected = [("E130", start, start + 1, start + 2)] if stale else []
            if actual != expected:
                raise AssertionError((name, stale, actual, expected))


if __name__ == "__main__":
    main()
