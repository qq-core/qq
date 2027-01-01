#!/usr/bin/env python3
"""Check shared descriptor stores through calls and method receivers."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .cases.escapes import CASES as ESCAPES
    from .cases.scfg_table_slots import table_slots
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from cases.escapes import CASES as ESCAPES
    from cases.scfg_table_slots import table_slots
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import ROOT, check


def stored_paths():
    # A pointer field adds a load. The inner fields can require a wide index
    # or pass through a long chain of inline records.
    for label, width, depth in (("wide", 64, 0), ("deep", 0, 6), ("relay", 64, 8), ("inline", 0, 16)):
        pad = ",".join(f"x{i}" for i in range(width)) + " uint, " if width else ""
        layers = "".join(f"struct L{i + 1}: next L{i}\n" for i in range(depth))
        first = "&p" + ".next" * depth if depth else "p"
        init = "L0{&row}"
        for i in range(depth):
            init = f"L{i + 1}{{{init}}}"
        body = f"link({first})"
        if label == "inline":
            place = "p" + ".next" * depth + ".row"
            body = f"{place}.view={place}.front.as_str()"
        for owner in ("front", "back"):
            source = f"""import std/str
struct Row: {pad}front,back str.Buf, view str
Row.close() uses alloc {{ front.close(); back.close() }}
struct L0: row *Row
{layers}link(p *L0): p.row.view=p.row.front.as_str()
relay(p *L{depth}): {body}
read() uint uses alloc:
 use row=Row{{front=str.buf_from("a") back=str.buf_from("b")}}
 holder={init}
 relay(&holder)
 text=row.view
 row.{owner}.clear()
 text.len
"""
            expected = (("E130", len(source.splitlines()), 2),) if owner == "front" else ()
            yield f"stored_{label}_{owner}", source, expected


def through_addresses():
    # A write through a copy of a pointer can reach the caller. A write
    # to the copy itself cannot change the caller's binding.
    both = ("previous", "current")
    for label, body, owners in (
        ("conditional", "if active: **slot=item", both),
        ("joined", "if active: set(*slot,item)\n else: set(*slot,item)", ("current",)),
        ("forwarded", "link=Link{slot}\n ref=&link\n if active: return\n set(*ref.slot,item)", both),
        ("local", "copy=**slot\n ref=&copy\n *ref=item", ("previous",)),
        ("rebound", "copy=**slot\n ref=&copy\n link=&ref\n if active: *link=*slot\n *ref=item", both),
        ("through", "copy=*slot\n ref=&copy\n **ref=item", ("current",)),
        ("choice", "**slot=item", both),
        ("rows", "*rows[if active: 0 else: 1].slot=item", both),
        ("declared", "selected=rows[if active: 0 else: 1]\n *selected.slot=item", both),
    ):
        parameter = "slot ***Pair"
        setup = "slot=&p"
        argument = "&slot"
        if label == "choice":
            setup = "q=left\n slot=if active: &p else: &q"
        if label in ("rows", "declared"):
            parameter = "rows []Row"
            setup = "q=left\n rows=[Row{&p},Row{&q}]"
            argument = "rows[..]"
        for owner in ("previous", "current", "adjacent"):
            source = f"""mut previous=[4,5]
mut current=[6,7]
mut adjacent=[8,9]
struct Pair: first,second *uint
struct Link: slot ***Pair
struct Row: slot **Pair
set(slot **Pair, item *Pair): *slot=item
store(active bool, {parameter}, item *Pair):
 {body}
read(active bool, left,right *Pair) uint uses state:
 left.first=&previous[0]
 right.first=&current[0]
 right.second=&adjacent[0]
 p=left
 {setup}
 store(active,{argument},right)
 saved={owner}[..]
 *p.first=3
 saved[0]
"""
            expected = (("E130", len(source.splitlines()), 2),) if owner in owners else ()
            yield f"pointer_slot_{label}_{owner}", source, expected
    for label, body in (("copy", "copy=*slot\n ref=&copy\n *ref=item"), ("caller", "*slot=item")):
        source = f"""struct Pair: first,second *uint
store(slot **Pair, item *Pair):
 {body}
read(slot **Pair):
 a=4
 b=5
 item=Pair{{&a,&b}}
 store(slot,&item)
"""
        expected = (("E122", len(source.splitlines()), 2),) if label == "caller" else ()
        yield "pointer_slot_lifetime_" + label, source, expected

    # Both a direct write and a call follow the two addresses at the join.
    for label, write, slot in (
        ("call", "store(link,item)", "right"),
        ("alias", "ref=&link\n store(*ref,item)", "right"),
        ("first", "*link.dest=item", "left"),
        ("second", "*link.dest=item", "right"),
    ):
        for owner in ("previous", "current", "adjacent"):
            source = f"""mut previous=[4,5]
mut current=[6,7]
mut adjacent=[8,9]
struct Pair: first,second *uint
struct Link: dest **Pair
pick(active bool, dest **Link, item *Link):
 if active: *dest=item
store(link *Link, item *Pair): *link.dest=item
read(active bool, a,b,item *Pair) uint uses state:
 {"a" if slot == "left" else "b"}.first=&previous[0]
 item.first=&current[0]
 item.second=&adjacent[0]
 left=a
 right=b
 p=Link{{&left}}
 q=Link{{&right}}
 link=&p
 pick(active,&link,&q)
 {write}
 saved={owner}[..]
 *{slot}.first=3
 saved[0]
"""
            expected = () if owner == "adjacent" else (("E130", len(source.splitlines()), 2),)
            yield f"pointer_slot_chain_{label}_{owner}", source, expected


def cases(*, selfhost_only=False):
    if selfhost_only:
        yield from through_addresses()
        yield from table_slots()
    yield from stored_paths()
    # A capture names an enclosing slot. A parameter binding belongs to this call.
    for label, kind, init, local, source in (
        ("text", "str", '""', 'b=str.buf_from("short")', "b.as_str()"),
        ("pointer", "*uint", "&outer", "b=9 as uint", "&b"),
        ("slice", "[]uint", "arr[..]", "b=[7 as uint]", "b[..]"),
    ):
        for mode in ("capture", "parameter", "outer"):
            bind = "value=" + init if mode != "parameter" else ""
            formal = "value " + kind if mode == "parameter" else ""
            arg = init if mode == "parameter" else ""
            src = init if mode == "outer" else source
            yield f"capture_{label}_{mode}", f'''import std/str
probe() uses alloc:
 outer=1 as uint
 arr=[1 as uint]
 {bind}
 cb=|{formal}| {{
  {local}
  value={src}
  _=value
 }}
 cb({arg})
''', (("E122", 8, 9),) if mode == "capture" else ()

    # A local alias keeps the position of its borrow when copied to a capture.
    for label, source, expected in (
        ("alias", "y=7; r=&y; q=r", (("E122", 4, 28),)),
        ("borrowed", "q=p", ()),
    ):
        yield "store_" + label, f"""f(p *uint):
 x=1
 q=&x
 c Fn() void = || {{ {source} }}
 c()
""", expected
    captured = next(c for c in ESCAPES if c.name == "w69_clos_store_local_cap_e122_err")
    yield captured.name, captured.code, (("E122", 4, 38),)

    for owner, expected in (("first", (("E130", 11, 4),)), ("second", ())):
        yield "replaced_" + owner, f"""import std/str
struct Pair: a,b str
Pair.copy(): b=a
read() uses alloc:
 first=str.buf_from("one")
 second=str.buf_from("two")
 q=Pair{{first.as_str(),second.as_str()}}
 q.copy()
 t=q.b
 {owner}.clear()
 _=t.len
""", expected
    for owner in ("first", "second"):
        yield "conditional_" + owner, f"""import std/vec
struct Pair: a,b []uint
copy(p *Pair,flag bool):
 if flag: p.b=p.a
read(flag bool) uses alloc mem:
 use first=vec.zeros<uint>(2)
 use second=vec.zeros<uint>(2)
 q=Pair{{first.as_slice(),second.as_slice()}}
 copy(&q,flag)
 t=q.b
 {owner}.push(1)
 _=t.len
""", (("E130", 12, 4),)
    yield "copy_after_join", """import std/str
struct Row: a,b,c str
set(p *Row,flag bool):
 tmp=p.a
 if flag: tmp=p.c
 p.b=tmp
read(flag bool) uses alloc:
 first=str.buf_from("one")
 last=str.buf_from("two")
 q=Row{first.as_str(),"old",last.as_str()}
 set(&q,flag)
 t=q.b
 last.clear()
 _=t.len
""", (("E130", 14, 4),)
    yield "enclosing_record", """import std/str
struct Pair: a,b str
struct Box: pair Pair
make(x str) Box: Box{Pair{x,"old"}}
copy(p *Pair): p.b=p.a
read() uses alloc:
 first=str.buf_from("one")
 second=str.buf_from("two")
 q=make(first.as_str())
 q.pair.b=second.as_str()
 copy(&q.pair)
 t=q.pair.b
 first.clear()
 _=t.len
""", (("E130", 14, 4),)
    yield "redirected_record_pointer", """import std/str
struct Pair: a,b str
struct Links: x,y *Pair
id(p *Pair) *Pair: p
redirect(l *Links): l.x=id(l.y)
copy(p *Pair): p.b=p.a
read() uses alloc:
 first=str.buf_from("one")
 second=str.buf_from("two")
 q=Pair{"old",second.as_str()}
 u=Pair{"left","right"}
 links=Links{&q,&u}
 redirect(&links)
 q.a=first.as_str()
 copy(links.x)
 t=q.b
 second.clear()
 _=t.len
""", (("E130", 18, 4),)
    yield "possible_target_with_inherited_loan", """import std/str
struct Pair: a,b str
make(s str) Pair: Pair{"old",s}
copy(p *Pair): p.b=p.a
read(flag bool) uses alloc:
 first=str.buf_from("one")
 second=str.buf_from("two")
 q=make(second.as_str())
 u=Pair{"left","right"}
 v=&q
 if flag: v=&u
 q.a=first.as_str()
 copy(v)
 t=q.b
 second.clear()
 _=t.len
""", (("E130", 16, 4),)
    for owner, expected in (("first", (("E130", 14, 4),)), ("last", ())):
        yield "reused_pointer_" + owner, f"""import std/str
struct Row: a,b,c str
left(p *Row): p.b=p.a
right(p *Row): p.c=p.b
read() uses alloc:
 first=str.buf_from("one")
 last=str.buf_from("two")
 q=Row{{first.as_str(),"old",last.as_str()}}
 p=&q
 left(p)
 right(p)
 t=q.c
 {owner}.clear()
 _=t.len
""", expected
    for owner in ("first", "last"):
        yield "copy_or_replace_" + owner, f"""import std/str
struct Pair: a,b str
make(s str) Pair: Pair{{"old",s}}
copy(p *Pair): p.b=p.a
read(flag bool) uses alloc:
 first=str.buf_from("one")
 last=str.buf_from("two")
 q=make("old")
 if flag:
  q.a=first.as_str()
  copy(&q)
 else:
  q=make(last.as_str())
 t=q.b
 {owner}.clear()
 _=t.len
""", (("E130", 16, 4),)
    for owner in ("first", "last"):
        yield "conditional_record_" + owner, f"""import std/str
struct Pair: a,b str
make(x str) Pair: Pair{{"old",x}}
Pair.copy(): b=a
read(flag bool) uses alloc:
 first=str.buf_from("one")
 last=str.buf_from("two")
 u=make(last.as_str())
 if flag:
  q=Pair{{first.as_str(),"old"}}
  q.copy()
  u=q
 t=u.b
 {owner}.clear()
 _=t.len
""", (("E130", 15, 4),)
    yield "conditional_literal", """import std/str
struct Pair: a,b str
make(s str) Pair: Pair{"old",s}
Pair.copy(): b=a
read(flag bool) uses alloc:
 owner=str.buf_from("one")
 q=make(owner.as_str())
 if flag:
  q.a="fixed"
  q.copy()
 t=q.b
 owner.clear()
 _=t.len
""", (("E130", 13, 4),)
    yield "copied_inline_pointer", """import std/str
struct Item: text str
struct Links: x,y *Item
struct Box: item Item,links Links
copy(p *Links): p.y=p.x
read() uses alloc:
 owner=str.buf_from("one")
 other=Item{"other"}
 spare=Item{"spare"}
 box=Box{Item{"old"},Links{&other,&spare}}
 box.links.x=&box.item
 copy(&box.links)
 box.links.y.text=owner.as_str()
 t=box.item.text
 owner.clear()
 _=t.len
""", (("E130", 16, 4),)
    yield "method_wrapper", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
Dst.save(x,y const []byte): put(x)
probe(x,y const []byte):
 d=Dst{s=y}
 d.save(x,y)
""", ()
    yield "explicit_self_receiver", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
Dst.save(x,y const []byte): self.put(x)
probe(x,y const []byte):
 d=Dst{s=y}
 d.save(x,y)
""", ()
    yield "wrapper_chain", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d *Dst,x,y const []byte): d.put(x)
forward(d *Dst,x,y const []byte): save(d,x,y)
probe(x,y const []byte):
 d=Dst{s=y}
 forward(&d,x,y)
""", ()
    yield "wrapper_reads_byte", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d *Dst,x,y const []byte) uint:
 d.put(x)
 y.len
probe(x,y const []byte) uint:
 d=Dst{s=y}
 save(&d,x,y)
""", ()
    yield "wrapper_unused_uint", """struct Dst: s const []uint
Dst.put(v const []uint): s=v
save(d *Dst,x,y const []uint): d.put(x)
probe(x,y const []uint):
 d=Dst{s=y}
 save(&d,x,y)
""", ()
    yield "named_wrapper", """struct Dst: s const []byte
put(value const []byte, d *Dst): d.s=value
save(d *Dst,x,y const []byte): put(d=d value=x)
probe(x,y const []byte):
 d=Dst{s=y}
 save(&d,x,y)
""", ()
    yield "mutable_sibling_backing", """struct Dst: s const []byte, rw []byte
Dst.put(v const []byte) { s=v; rw[0]=0 }
save(d *Dst,x,y const []byte) uint:
 d.put(x)
 y[0] as uint
probe(x const []byte,y []byte) uint:
 d=Dst{s=y,rw=y}
 save(&d,x,y)
""", (("E132", 7, 4), ("E132", 8, 2))
    yield "shared_descriptor_slot", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d *Dst,x const []byte,q const *Dst) uint:
 d.put(x)
 q.s.len
probe(x,y const []byte) uint:
 d=Dst{s=y}
 save(&d,x,&d)
""", (("E132", 8, 2),)
    yield "aliased_forwarded_destinations", """struct Dst: s const []byte
Dst.put(v const []byte): s=v
save(d,e *Dst,x const []byte) uint:
 e.put(x)
 d.s.len
probe(x,y const []byte) uint:
 d=Dst{s=y}
 save(&d,&d,x)
""", (("E132", 8, 2),)
    yield "projected_receiver", """struct Dst: s const []byte, rw []byte
Dst.put(v const []byte) { s=v; rw[0]=0 }
struct Outer: d *Dst, alias const []byte
save(o *Outer,x,y const []byte) uint:
 o.d.put(x)
 y.len
probe(x const []byte,y []byte) uint:
 d=Dst{s=y,rw=y}
 o=Outer{d=&d,alias=y}
 save(&o,x,y)
""", (("E132", 8, 4), ("E132", 9, 4), ("E132", 10, 2))
    yield "enum_receiver_forwarder", """enum Tag: first, second
struct Dst: s const []byte
Dst.put(v const []byte): s=v
Tag.save(d *Dst,x,y const []byte): d.put(x)
probe(tag Tag,x,y const []byte):
 d=Dst{s=y}
 tag.save(&d,x,y)
""", (("E132", 7, 2),)
    yield "overlap_call", """struct Counter: n uint
write(x *Counter,y const *Counter): x.n=y.n+1
check(x *Counter): write(x,x)
""", (("E132", 3, 20),)
    yield "overlap_method", """struct Counter: n uint
Counter.write(y const *Counter): n=y.n+1
check(x *Counter): x.write(x)
""", (("E132", 3, 20),)
    yield "forwarded_return_view", """struct Dst: s const []uint
Dst.put(v const []uint): s=v
save(d *Dst,x,y const []uint) const []uint:
 d.put(x)
 y
probe(x const []uint) const []uint:
 d=Dst{s=x}
 data uint[2]=[3,5]
 save(&d,x,data[:])
""", (("E132", 9, 2), ("E122", 6, 1))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    compilers, mode = parse_compilers(parser)
    passed = total = 0
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_forwarded_store_", dir=ROOT / "target") as folder:
        for name, source, expected in cases(selfhost_only=len(compilers) == 1):
            total += 1
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            results = [check(binary, path) for binary in compilers]
            first = results[0]
            if not matching_results(results) or first[1] or first[0] != Counter(expected):
                print("FAIL", name, [item[:2] for item in results], "expected", expected)
                continue
            passed += 1
    print(f"Forwarded record stores passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
