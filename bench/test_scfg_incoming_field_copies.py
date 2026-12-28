#!/usr/bin/env python3
"""Check incoming pointer copies and their backing loans across direct calls."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check


def example(*, update="o.entry.values.push(2)", before="", call="advance(o)", result="p.values.len",
            helper="", fields="", setup="", init="", entry="&e"):
    return f"""import std/vec
struct Entry: values Vec<uint>
struct Owner: entry *Entry, log Vec<uint>{fields}
{helper}advance(o *Owner) uses alloc mem:
 o.log.push(1)
 {update}
read(o *Owner) uint uses alloc mem:
 p=o.entry
 {before}{call}
 {result}
main() int uses alloc mem:
 use e=Entry{{}}
 e.values.push(0)
 {setup}use o=Owner{{entry={entry}{init}}}
 read(&o) as int
"""


def cases():
    # The mutation may grow both vectors. The pointer to the independent entry still names its header.
    yield "copy", example(), []
    yield "forward", example(helper="relay(o *Owner) uses alloc mem: advance(o)\n", call="relay(o)"), []
    yield "null_test", example(helper="present(p *Entry) bool uses mem: (p as uint)!=0\n"), []
    yield "scalar", example(call="advance(n=2,o=o)", update="o.entry.values.push(n)").replace(
        "advance(o *Owner)", "advance(o *Owner,n uint)"), []
    for name, before, result, line, col in (
        ("slot", "v=&o.entry", "(*v).values.len", 11, 4),
        ("slice", "v=p.values.as_slice()", "v[0]", 11, 2),
        ("mixed", "v=p.values.as_slice()", "p.values.len+v[0]", 11, 15),
        ("element_alias", "q=p\n v=&q.values[0]", "p.values.len+*v", 12, 2),
        ("rebind", "if o.log.len==0: p=o.entry", "p.values.len", 11, 2),
    ):
        yield name, example(before=before + "\n ", result=result), [("E130", line, col)]
    yield "slot_write", example(update="o.entry=o.other", fields=", other *Entry", setup="use q=Entry{}\n ",
                                init=" other=&q"), [("E130", 10, 2)]
    for name, update in (("parent", "*o=Owner{entry=o.entry}"), ("entry", "*o.entry=Entry{}")):
        yield name, example(update=update), [("E123", 6, 2), ("E130", 10, 2)]
    yield "store", example(update="store(o.entry,Entry{})"), [("E130", 10, 2)]
    yield "store_alias", example(update="q=o.entry\n store(q,Entry{})"), [("E130", 11, 2)]
    yield "close_alias", example(update="o.entry.values.push(2)\n q=o.entry\n q.values.close()"), [("E130", 12, 2)]
    yield "deferred_close", example(update="o.entry.values.push(2)\n defer { o.entry.values.close() }"), [
        ("E130", 11, 2)]
    yield "indirect", example(before="go=advance\n ", call="go(o)"), [("E130", 11, 2)]
    yield "cast", example(helper="address(p *Entry) uint uses mem: p as uint\n"), [("E130", 11, 2)]
    yield "open", example().split("main()")[0], [("E130", 10, 2)]
    # A local witness for the type cannot make another instance inside a table stable.
    yield "table", example(update="o.box.t.push(Entry{})", helper="struct Box: t Vec<Entry>\n",
                           fields=", box *Box", setup="_=&e\n use b=Box{}\n b.t.push(Entry{})\n ",
                           entry="&b.t[0]", init=" box=&b"), [("E130", 11, 2), ("E132", 18, 8)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_incoming_", dir=ROOT / "target") as folder:
        for total, (name, source, expected) in enumerate(cases(), start=1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in binaries)
            if first != second or first[0] != Counter(expected) or first[1]:
                print(f"FAIL {name}", first[:2], second[:2], "expected", expected)
                failed += 1
    print(f"Incoming field copies passed {total - failed}/{total} paired cases")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
