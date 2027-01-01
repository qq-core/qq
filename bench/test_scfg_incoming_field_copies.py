#!/usr/bin/env python3
"""Check incoming pointer copies and their backing loans across direct calls."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from test_scfg_cutover_gate import ROOT, check
from scfg_test_args import matching_results, parse_compilers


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


def wrapped_fields():
    block = """struct Block: words uint[2]
Block.replace(): words=[1,2]
"""
    for name, ty, value, tail, bad in (
        ("optional", "?[]uint", "first.words[:]", "v=h.cached else return 0\n v.len", [(8, 4), (9, 2)]),
        ("pointer", "?*uint", "&first.words[0]", "v=h.cached else return 0\n *v", [(8, 4), (9, 3)]),
        ("tuple", "([]uint,uint)", "(first.words[:],second.words[1])", "h.cached.0.len", [(8, 2)]),
        ("pair", "([]uint,*uint)", "(first.words[:],&second.words[0])", "h.cached.0.len+*h.cached.1", [(8, 2)]),
    ):
        for field in ("first", "second"):
            source = block + f"""struct Holder: first Block,second Block,cached {ty}
Holder.save(): trust {{ self.cached={value} }}
read(h *Holder) uint:
 h.save()
 h.{field}.replace()
 {tail}
"""
            expected = [("E130", line, col) for line, col in bad] if field == "first" or name == "pair" else []
            yield f"wrapped_{name}_{field}", source, expected
    for field in ("first", "second"):
        source = block + f"""Block.pair() ([]uint,uint): (words[:],1)
struct Holder: first Block,second Block,cached ([]uint,uint)
Holder.save(): trust {{ cached=first.pair() }}
Holder.change(): {field}.replace()
read(h *Holder) uint:
 h.save()
 h.change()
 h.cached.0.len
"""
        yield f"returned_pair_{field}", source, [("E130", 10, 2)] if field == "first" else []
    # Writing through the stored pointer must still reach the original block.
    for name, ty, value, write in (("direct", "*Block", "&first", "cached"),
                                   ("tuple", "(*Block,uint)", "(&first,1)", "cached.0")):
        source = block + f"""struct Holder: first Block,cached {ty}
Holder.save(): trust {{ cached={value} }}
Holder.change(): {write}.replace()
read(h *Holder) uint:
 h.save()
 v=h.first.words[:]
 h.change()
 v.len
"""
        yield f"stored_write_{name}", source, [("E130", 10, 2)]


def aggregate_fields():
    block = """struct Block: words uint[2]
Block.replace(): words=[1,2]
"""
    record = "struct Cache: part []uint"
    variant = "enum Cache: Full([]uint)\nsize(c Cache) uint: match c { Cache.Full(v): v.len }"
    for name, decl, ty, save, read, sites in (
        ("record", record, "Cache", "Cache{part=first.words[:]}", "h.cached.part.len", [(9, 2)]),
        ("array", record, "Cache[2]", "[Cache{part=first.words[:]},Cache{}]", "h.cached[0].part.len", [(9, 2)]),
        ("enum", variant, "Cache", "Cache.Full(first.words[:])", "size(h.cached)", [(10, 7)]),
    ):
        for field in ("first", "second"):
            source = block + decl + f"""
struct Holder: first Block,second Block,cached {ty}
Holder.save(): trust {{ cached={save} }}
read(h *Holder) uint:
 h.save()
 h.{field}.replace()
 {read}
"""
            yield name + "_" + field, source, [("E130", *s) for s in sites] if field == "first" else []

    for name, ty, place, read in (
        ("tuple_slot", "([]uint,uint)", "self.cached.0", "cached.0"),
        ("named_slot", "Cache", "cached.part", "cached.part"),
        ("array_slot", "[2][]uint", "self.cached[0]", "cached[0]"),
        ("nested_slot", "Cache[2]", "cached[1].part", "cached[1].part"),
    ):
        for field in ("first", "second"):
            source = block + record + f"""
struct Holder: first Block, second Block, cached {ty}
Holder.save(): trust {{ {place}=first.words[:] }}
read(h *Holder) uint:
 h.save()
 h.{field}.replace()
 h.{read}.len
"""
            yield name + "_" + field, source, [("E130", 9, 2)] if field == "first" else []

    # One method returns both inputs and the other ignores its receiver.
    for name, ty, payload, active in (
        ("both", "([]uint,[]uint)", "(words[:],other)", ("first", "second")),
        ("argument", "([]uint,uint)", "(other,1)", ("second",)),
    ):
        for field in ("first", "second", "third"):
            source = block + f"""Block.pair(other []uint) {ty}: {payload}
struct Holder: first Block,second Block,third Block,cached {ty}
Holder.save(): trust {{ cached=first.pair(second.words[:]) }}
read(h *Holder) uint:
 h.save()
 h.{field}.replace()
 h.cached.0.len
"""
            yield "method_" + name + "_" + field, source, [("E130", 9, 2)] if field in active else []

    for field in ("first", "second"):
        source = block + f"""struct Holder: first Block,second Block,cached ([]uint,uint)
Holder.save(): trust {{ cached=(first.words[:],1) }}
Holder.get() ([]uint,uint): cached
read(h *Holder) uint:
 h.save()
 ret=h.get()
 h.{field}.replace()
 ret.0.len
"""
        yield "getter_" + field, source, [("E130", 10, 2)] if field == "first" else []

    # A second projection cannot reinterpret an unrepresented outer field as field zero.
    pad = ",".join(f"p{i}" for i in range(63))
    source = block + f"""struct Holder: {pad} uint,first Block,cached ([]uint,uint)
Holder.save(): trust {{ cached=(first.words[:],1) }}
read(h *Holder) uint:
 h.save()
 h.first.replace()
 h.cached.0.len
"""
    yield "wide_source", source, [("E130", 8, 2)]

    for field in ("a", "b"):
        source = f"""import std/mem
struct Holder: a mem.Arena,b mem.Arena,cached (?str,uint)
Holder.save() uses alloc: trust {{ cached=(a.dup("key"),1) }}
read(h *Holder) uint uses alloc:
 h.save()
 h.{field}.reset()
 text=h.cached.0 else return 0
 text.len
"""
        yield "arena_" + field, source, [("E130", 7, 7), ("E130", 8, 2)] if field == "a" else []


def cases():
    yield from wrapped_fields()
    yield from aggregate_fields()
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
    # The push invalidates the copied view and the deferred close also expires its owner.
    yield "deferred_close", example(update="o.entry.values.push(2)\n defer { o.entry.values.close() }"), [
        ("E130", 11, 2), ("E130", 11, 2)]
    yield "indirect", example(before="go=advance\n ", call="go(o)"), [("E130", 11, 2)]
    yield "cast", example(helper="address(p *Entry) uint uses mem: p as uint\n"), [("E130", 11, 2)]
    yield "open", example().split("main()")[0], [("E130", 10, 2)]
    # A local witness for the type cannot make another instance inside a table stable.
    yield "table", example(update="o.box.t.push(Entry{})", helper="struct Box: t Vec<Entry>\n",
                           fields=", box *Box", setup="_=&e\n use b=Box{}\n b.t.push(Entry{})\n ",
                           entry="&b.t[0]", init=" box=&b"), [("E130", 11, 2), ("E132", 18, 8)]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_incoming_", dir=ROOT / "target") as folder:
        for total, (name, source, expected) in enumerate(cases(), start=1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            results = [check(binary, path) for binary in binaries]
            first = results[0]
            if not matching_results(results) or first[0] != Counter(expected) or first[1]:
                print(f"FAIL {name}", [item[:2] for item in results], "expected", expected)
                failed += 1
    print(f"Incoming field copies passed {total - failed}/{total} {mode} cases")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
