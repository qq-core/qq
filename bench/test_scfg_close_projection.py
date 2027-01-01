#!/usr/bin/env python3
"""Check direct and dereferenced pointer close invalidation."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from cases import build_cases
from scfg_replacement_cases import restore_cases
from scfg_returned_field_cases import returned_field_cases
from safety_cfg_parity import CASES as SHADOW_CASES
from scfg_cutover_report import GateError, check_report, fixture_errors
from scfg_test_args import parse_compilers

ROOT = Path(__file__).resolve().parents[1]
SOURCE = '''import std/str
f_direct() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 b.close()
 v.len
f_one() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 p=&b
 p.close()
 v.len
f_one_deref() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 p=&b
 (*p).close()
 v.len
f_two() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 p=&b
 q=&p
 (*q).close()
 v.len
f_three() uint uses alloc:
 b=str.buf_from("owner")
 v=b.as_str()
 p=&b
 q=&p
 r=&q
 (**r).close()
 v.len
'''
EXPECTED_LINES = (6, 12, 18, 25, 33)


def cases():
    yield "levels", SOURCE, tuple(("E130", n) for n in EXPECTED_LINES)
    yield "loop_result", """struct Item: n uint
Item.close(): n=0
read(i uint) ?Item!missing:
 if i==99: fail missing
 if i==1: return Item{i}
 none
check(n uint)!missing:
 for i..n:
  _=read(i)?==none
""", ()
    yield from returned_field_cases()
    # Closing a descriptor does not close the data borrowed by its elements.
    yield "live_copy", SHADOW_CASES["borrowed_copy_live"][0], ()
    yield "closed_table", SHADOW_CASES["borrowed_table_closed"][0], (("E130", 9),)
    # A pointer returned by a call lacks the drop slot of a direct local address.
    entry = "struct Entry: n uint\nEntry.close(): n=0\n"
    local = entry + "take(p *Entry) *Entry: p\nf():\n e=Entry{1}\n"
    for name, addr, expected in (
        ("local", "&e", ()), ("call", "take(&e)", (("E123", 7),)),
    ):
        yield "owner_address_" + name, local + f" p={addr}\n *p=Entry{{2}}\n", expected
    yield "owner_address_optional", local.replace(") *Entry:", ") ?*Entry:") + (
        " if p=take(&e):\n  *p=Entry{2}\n"), (("E123", 7),)
    # A fixed array owns its elements. A slice only describes the caller's storage.
    for name, ty, expected in (
        ("array", "Entry[2]", ()), ("slice", "[]Entry", (("E123", 5),)),
    ):
        yield "owner_slot_" + name, entry + f"put(e {ty}):\n p=&e[0]\n *p=Entry{{2}}\n", expected
    for name, address, expected in (
        ("fresh", "p=&*a", ()), ("copy", "p=a", (("E123", 7),)),
        ("rebind", "p=&e; p=&e", (("E123", 7),)),
        ("addressed", "p=&e; _=&p", (("E123", 7),)),
    ):
        yield "owner_slot_" + name, entry + f"put():\n e=Entry{{1}}\n a=&e\n {address}\n *p=Entry{{2}}\n", expected
    # Only the pointer initialized outside the loop carries a rebind to the next iteration.
    for name, setup, reset, expected in (
        ("carried", "p=&e", "", (("E123", 6),)),
        ("fresh", "_=e.n", "p=&e; ", ()),
    ):
        yield "owner_loop_" + name, entry + (
            f"put(a *Entry):\n e=Entry{{0}}\n {setup}\n for i..2 {{ {reset}*p=Entry{{i}}; p=a }}\n"), expected
    for name, release, expected in (
        ("missing", "_=c", (("E123", 5),)),
        ("explicit", "drop_val(p)", ()),
        ("conditional", "if c: drop_val(p)", (("E123", 5),)),
        ("branches", "if c { p.close() } else { drop_val(p) }", ()),
        ("other", "drop_val(q)", (("E123", 5),)),
        ("redirect", "drop_val(p); p=q", (("E123", 5),)),
        ("reused", "drop_val(p); *p=Entry{1}", (("E123", 5),)),
    ):
        yield "owner_store_" + name, entry + f"put(p,q *Entry,c bool):\n {release}\n *p=Entry{{2}}\n", expected

    base = """struct Ref: p *uint
Ref.close(): _=p
pass(p *Ref) *Ref: p
f(n uint):
 h=Ref{&n}
"""
    for name, action in (
        ("direct", "h.close()"),
        ("explicit", "q=&h; (*q).close()"),
        ("chain", "q=&h; r=&q; (**r).close()"),
        ("helper", "q=pass(&h); q.close()"),
    ):
        yield name, base + f" {action}\n _=n\n", ()
    yield "receiver", base + " q=&h; (*q).close()\n _=h.p\n", (("E123", 7),)
    yield from replacements()
    yield from payload_summary_cases()
    # A conditional pointer can reach its own owner, even when a sibling was assigned first.
    yield "conditional_field", entry + """struct Pair: left,right *Entry
f(input Pair,c bool):
 a=Entry{1}
 b=Entry{2}
 p=input
 p.right=&b
 if c: p.left=&a
 p.left.close()
 _=b.n
 _=a.n
""", (("E123", 12),)
    # The selected owner loses its view. The sibling remains usable.
    pair = """struct Owner: n uint
Owner.close(): n=0
Owner.view() *uint: &n
struct Pair: x,y *Owner
f():
 a=Owner{1}
 b=Owner{2}
 v=a.view()
 w=b.view()
 h=Pair{&a,&b}
 p=&h
 q=&p
 (**q).x.close()
 _=*w
 _=*v
"""
    yield "projected", pair, (("E130", 15),)
    drop = pair.replace("f():", "release(p *Pair): drop_val(p.x)\nf():").replace("(**q).x.close()", "release(*q)")
    yield "projected_drop", drop, (("E123", 14), ("E130", 16))
    yield "drop_rebound", """struct Owner: n uint
Owner.close(): n=0
release(p *Owner):
 local=Owner{1}
 q=p
 q=&local
 drop_val(q)
f() uint:
 a=Owner{2}
 release(&a)
 a.n
""", ()
    close_field = pair.replace("f():", "Pair.close(): x.close()\nf():")
    yield "borrowed_owner", close_field.replace("(**q).x.close()", "p.close()"), (("E123", 14),)
    # Dropping the inline record reaches a borrowed owner only through a child cleanup.
    for name, close in (("storage", ""), ("direct", "p.close()"), ("defer", "defer p.close()"), ("callback", "cb(p)")):
        method = "Loan.close(): " + close if close else ""
        yield "inline_" + name, f"""struct Owner: n uint
Owner.close(): n=0
struct Loan: p *Owner, cb fn(*Owner)
{method}
struct State: loan Loan, own Owner
struct Holder: value State
Holder.close(): drop_val(&value)
run(cb fn(*Owner)):
 o=Owner{{1}}
 h=Holder{{value=State{{loan=Loan{{p=&o =cb}} own=Owner{{2}}}}}}
""", (("E123", 10),) if close else ()
    # A sibling field can still be read after the record's pointer loses its owner.
    record = """struct Owner: n uint
Owner.close(): n=0
struct Counter: n uint
Counter.load() uint: n
struct Record: count Counter, ptr *Owner
Record.read() uint: ptr.n
take(r Record) uint: r.ptr.n
f() uint:
 o=Owner{1}
 r=Record{ptr=&o count=Counter{7}}
 o.close()
"""
    deferred = """struct Item: n uint
Item.close(): n=0
struct Pair: left,right *Item
struct Box: pair Pair
f(use box *Box,q,r *Item):
 defer (*box.pair.left).close()
"""
    for name, write, replaced in (
        ("field", "pair.left=q", True),
        ("parent", "box.pair=Pair{q,r}", True),
        ("later", "defer box.pair.left=q", True),
        ("sibling", "pair.right=q", False),
        ("pointee", "pair.left.n+=1", False),
    ):
        yield "defer_" + name, deferred + f" {write}\n", (("E123", 7),) if replaced else ()
    indirect = """struct Item: n uint
Item.close(): n=0
struct Link: pp **Item
f(h *Link,q *Item):
 defer (**h.pp).close()
"""
    yield "defer_inner_pointer", indirect + " *h.pp=q\n", (("E123", 6),)
    yield "defer_inner_pointee", indirect + " (**h.pp).n=1\n", ()
    for name, expr, stale in (
        ("sibling_method", "r.count.load()", False),
        ("sibling_field", "r.count.n", False),
        ("selected_pointer", "r.ptr.n", True),
        ("record_method", "r.read()", True),
        ("record_argument", "take(r)", True),
    ):
        yield name, record + f" {expr}\n", (("E130", 12),) if stale else ()
    copied = record.replace(" o.close()", " c=r.count\n o.close()")
    yield "sibling_copy_before_close", copied + " c.load()\n", ()
    retained = copied.replace(" c=r.count", " c=r.ptr")
    yield "pointer_copy_before_close", retained + " c.n\n", (("E130", 13),)
    # The implicit field still belongs to the parameter inside a shadowing scope.
    # Its direct read and the synthetic address must report the same close once.
    yield "shadowed_use_field", """struct Item: n uint
Item.close(): n=0
struct H: p *Item
alias(use row *H,q *Item) uint:
 p=q
 if true:
  defer { row uint=0; p.close() }
 q.n
""", (("E123", 8),)
    pointer = """struct Item: n uint
Item.close(): n=0
rebind(a,b,c *Item):
 p=a
"""
    for name, cleanup, pinned in (
        ("drop", "drop_val(p)", True),
        ("address", "drop_val(&*p)", False),
        ("shadow", "{ p *Item=c; p.close() }", False),
    ):
        code = pointer + f" defer {cleanup}\n p=b\n"
        yield "defer_" + name, code, (("E123", 6),) if pinned else ()
    yield from generated_partial_cases()
    yield from deferred_snapshot_cases()
    yield from vector_descriptor_cleanup()
    fixtures = {c.name: c.code for c in build_cases()}
    for case, expected in (
        ("defer_pointer_rebind", (("E123", 7), ("E123", 13), ("E123", 19))),
        ("defer_pointer_scope", ()),
        ("w106_match_destructor_summary", tuple(("E123", line) for line in (8, 9, 13, 14))),
        ("slot_defer_rebind", (("E123", 15),)),
        ("defer_pointer_field_valid", ()),
        ("with_cleanup_replace", ()),
        ("drop_box_nested_reader", ()),
        ("drop_box_nested_close", (("E123", 8),)),
        ("mutability_shared_lock_released", (("E130", 6),)),
    ):
        yield case, fixtures[case], expected


def vector_descriptor_cleanup():
    source = """import std/vec
struct Context: marker uint
Context.close(): marker=0
struct Inner: context *Context,buffers Vec<*Context>
inner(c *Context) Inner uses alloc:
 Inner{context=c buffers=vec.new<*Context>()}
struct Wrapper: inner Inner,owned Context
wrapper(c *Context) Wrapper uses alloc:
 Wrapper{inner=inner(c) owned=Context{3}}
Wrapper.close() uses alloc mem:
 owned.close()
 drop_val(&inner)
exercise() uses alloc mem:
 use c=Context{2}
 use w=wrapper(&c)
 _=w.inner.context.marker
"""
    yield "drop_vector_descriptors", source, ()
    literal = " use w=Wrapper{inner=Inner{context=&c buffers=vec.new<*Context>()} owned=Context{3}}"
    yield "drop_vector_descriptor_literal", source.replace(" use w=wrapper(&c)", literal), ()
    explicit = source.replace(" owned.close()", " inner.context.close()\n owned.close()")
    yield "drop_vector_and_pointee", explicit, (("E123", 16),)
    owning = source.replace("*Context>", "ClosingItem>").replace(
        "struct Inner:", "struct ClosingItem: owner *Context\nClosingItem.close(): owner.close()\nstruct Inner:"
    ).replace(
        " Inner{context=c buffers=vec.new<ClosingItem>()}",
        " buffers=vec.new<ClosingItem>()\n buffers.push(ClosingItem{c})\n Inner{context=c buffers=buffers}",
    )
    yield "drop_vector_owning_elements", owning, (("E123", 19),)


def generated_partial_cases():
    # Generated cleanup follows inline owning fields through each structural boundary.
    pair = """struct Part: n uint
Part.close(): n=0
struct Pair: left,right Part
"""
    yield "generated_nested", pair + """struct Middle: pair Pair
struct Outer: middle Middle
finish(p *Outer):
 p.middle.pair.right.close()
 drop_val(&p.middle)
""", (("E123", 8),)
    yield "generated_replaced", pair + """struct Outer: pair Pair
finish(p *Outer):
 p.pair.right.close()
 p.pair.right=Part{3}
 drop_val(&p.pair)
""", ()
    yield "generated_selective", pair + """Pair.close(): left.close()
struct Middle: pair Pair
struct Outer: middle Middle
finish(p *Outer):
 p.middle.pair.right.close()
 drop_val(&p.middle)
""", ()
    yield "generated_borrowed", pair + """struct Mixed: inline Pair, other *Pair
struct Outer: value Mixed
finish(p *Outer):
 p.value.other.right.close()
 drop_val(&p.value)
""", ()
    yield "generated_disjoint", pair + """struct Top: a,b Pair
finish(top *Top):
 top.a.right.close()
 drop_val(&top.b)
""", ()
    yield "generated_guarded_alias", pair + """struct Top: a,b Pair
finish(top *Top, flag bool):
 q=if flag: &top.a else: &top.b
 if flag:
  q.right.close()
  drop_val(&top.b)
""", ()
    yield "generated_named_alias", pair + """struct Top: a,b Pair
probe(top *Top):
 q=&top.a
 q.right.close()
 drop_val(&top.a)
""", (("E123", 8),)


def deferred_snapshot_cases():
    item = """struct Item: n uint
Item.close(): n=0
"""
    helper = item + """Item.finish(): self.close()
pair(other,target *Item): target.close()
f(a,b,c *Item):
 p=a
"""
    for name, cleanup, pinned in (
        ("receiver", "p.finish()", True),
        ("named", "pair(target=p,other=c)", True),
        ("sibling", "pair(target=c,other=p)", False),
        ("shadow", "{ p *Item=c; p.finish() }", False),
    ):
        yield "helper_" + name, helper + f" defer {cleanup}\n p=b\n", (("E123", 8),) if pinned else ()
    # A use binding snapshots its pointer. Later writes select a different owner.
    snapshot = item + """f():
 a=Item{1}
 b=Item{2}
 q=&a
 while true:
  use p=q
  q=&b
  break
"""
    for read, expected in (("q", ()), ("a", (("E123", 11),))):
        yield "snapshot_" + read, snapshot + f" _={read}.n\n", expected


def managed_cases():
    owner = "struct Owner: n uint\nOwner.close(): n=0\n"
    yield "managed_conditional_helper", owner + """maybe(p *Owner,flag bool): if flag: p.close()
close(flag bool):
 use a=Owner{1}
 maybe(&a,flag)
""", (("E123", 6, 2),)
    yield "managed_conditional_branch", owner + """close(flag bool):
 use a=Owner{1}
 if flag: a.close()
""", (("E123", 5, 11),)
    yield "managed_same_line", owner + """close():
 use a=Owner{1}
 use b=Owner{2}
 a.close(); b.close()
""", (("E123", 6, 2), ("E123", 6, 13))

    named = owner + """close(flag bool):
 a=Owner{1}
 b=Owner{2}
 p=if flag: &a else: &b
 use q=p
 if flag: return
 _=q.n
"""
    yield "managed_named_choice", named, (("E123", 7, 2),)
    yield "managed_same_owner", named.replace("else: &b", "else: &a"), ()
    yield "managed_named_same_line", owner + """close(flag bool) {
 a=Owner{1}; b=Owner{2}
 c=Owner{3}; d=Owner{4}
 p=if flag: &a else: &b
 r=if flag: &c else: &d
 use q=p; use s=r
}
""", (("E123", 8, 2), ("E123", 8, 11))
    yield "managed_incoming_choice", owner + """close(a,b *Owner,flag bool):
 p=if flag: a else: b
 use q=p
""", ()


def check(binary: Path, source_path: Path, columns: bool, *, frontend_ok: bool) -> tuple[tuple, ...]:
    result = subprocess.run(
        [str(binary), "check", "--json", "--safety-cfg-cutover", str(source_path.relative_to(ROOT))],
        cwd=ROOT,
        env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        timeout=60,
        text=True,
        capture_output=True,
    )
    data = json.loads(result.stdout)
    check_report(data, result.returncode, require_solver_work=True)
    if data["safety_cfg_cutover"]["frontend_ok"] != frontend_ok:
        raise GateError(f"{binary} had unexpected frontend status for {source_path.name}")
    local = []
    for error in fixture_errors(data, source_path, ROOT):
        row = (error["code"], error["line"])
        local.append((*row, error["col"]) if columns else row)
    return tuple(sorted(local))


def payload_summary_cases():
    owner = """struct Item: n uint
Item.close(): n=0
struct Pair: a,b Item
enum E: One(*Item,*Item), Two(*Item,*Item), Empty
"""
    # Isolate the surviving alias from the independent cleanup of an owned pair.
    for name, rebind, joined in (("overwrite", "q=b", False), ("join", "if flag: q=b", True)):
        helper = owner + f"""finish(a,b *Item,flag bool):
 q=a
 {rebind}
 use x=q
"""
        body = " finish(&p.a,&p.b,flag)\n _=p.a.n\n"
        yield "use_alias_" + name, helper + "f(p *Pair,flag bool):\n" + body, (("E123", 11),) if joined else ()
        local = helper + "f(flag bool):\n p=Pair{Item{1} Item{2}}\n" + body
        yield "use_alias_owned_" + name, local, (("E123", 11), ("E123", 12)) if joined else (("E123", 11),)
    for mode, ty, action, arg in (("drop", "E", "drop_val(x)", "e"), ("use", "*E", "use q=x", "&e")):
        helper = f"finish(e {ty}): match e {{ One(x,_) | Two(_,x): {action}, _: return }}"
        for tag, selected in (("One", "a"), ("Two", "b")):
            for field in ("a", "b"):
                code = owner + f"""{helper}
f():
 p=Pair{{Item{{1}} Item{{2}}}}
 e=E.{tag}(&p.a,&p.b)
 finish({arg})
 _=p.{field}.n
"""
                yield f"payload_{mode}_{tag}_{field}", code, (("E123", 10),) if field == selected else ()


def replacements():
    # Closing the whole receiver on every path leaves no conditional close at the caller.
    owner = """struct Item: n uint
Item.close(): n=0
"""
    receiver = owner + """release(p *Item): p.close()
Item.finish(flag bool): release(self)
wrap(p *Item,flag bool): p.finish(flag)
f(flag bool):
 x=Item{1}
 wrap(&x,flag)
"""
    yield "forward_receiver", receiver, ()
    yield "conditional_receiver", receiver.replace(": release(self)", ": if flag: release(self)"), (("E123", 8),)

    yield "receiver_shadow", owner + """Item.finish(other *Item) { self *Item=other; self.close() }
wrap(p,other *Item): p.finish(other)
f(other *Item) uint:
 x=Item{1}
 wrap(&x,other)
 x.n
""", ()
    yield "receiver_address", owner + "Item.finish(q *Item) { r=&self; *r=q; self.close() }\n", (("E114", 3),)

    yield from restore_cases(owner)

    # A field operand may exit before the store, leaving the pointee closed.
    literal = owner + """maybe(flag bool) ?uint: if flag: 3 else: none
reset(p *Item,flag bool) ?bool { p.close(); *p=Item{3}; true }
f(flag bool) uint:
 x=Item{1}
 _=reset(&x,flag)
 x.n
"""
    yield "literal", literal, ()
    yield "literal_exit", literal.replace("Item{3}", "Item{maybe(flag)?}"), (("E123", 7), ("E123", 8))
    alias = literal.replace("p.close(); *p", "q=p; p.close(); *q")
    yield "literal_alias", alias, (("E123", 4), ("E123", 8), ("E130", 4))

    update = """import std/str
struct Table: pool str.Buf
Table.close() uses alloc: pool.close()
replace(t *Table,flag bool) uses alloc:
 staged=Table{}
 if flag { t.close(); *t=staged }
read(flag bool) uint uses alloc:
 t=Table{}
 replace(&t,flag)
 t.pool.len
"""
    yield "replaced", update, ()
    passed = update.replace("flag bool) uses alloc:\n staged=Table{}", "flag bool,staged Table) uses alloc:").replace("replace(&t,flag)", "replace(&t,flag,Table{})")
    yield "passed_owner", passed, ()
    matched = update.split("replace(", 1)[0] + """enum Stage: Full(Table), Empty
replace(t *Table,staged Stage) uses alloc:
 match staged:
  .Full(staged) { t.close(); *t=staged }
  .Empty: return
read() uint uses alloc:
 t=Table{}
 replace(&t,Stage.Full(Table{}))
 t.pool.len
"""
    yield "matched_owner", matched, ()
    yield "replaced_view", update.replace(" replace(&t", " v=t.pool.as_str()\n replace(&t").replace(" t.pool.len", " v.len"), (("E130", 11),)
    partial = update.replace("if flag { t.close(); *t=staged }", "t.close(); if flag: *t=staged")
    yield "conditional_write", partial, (("E123", 9), ("E123", 10))
    other = update.replace("read(flag", " if !flag: t.close()\nread(flag")
    yield "independent_close", other, (("E123", 10), ("E123", 11))
    drop = """import std/str
replace(flag bool,dst *str.Buf) !bad uses alloc:
 if flag: fail bad
 next=str.buf_from("new")
 drop_val(dst)
 *dst=next
read(flag bool) uint uses alloc:
 b=str.buf_from("old")
 replace(flag,&b) !bad: return b.len
 b.len
"""
    yield "drop_replaced", drop, ()
    after = drop.replace(" if flag: fail bad\n", "").replace(" *dst=next", " if flag: fail bad\n *dst=next")
    yield "drop_early_exit", after, (("E123", 9), ("E123", 9), ("E123", 10))
    yield "prior_exit", """import std/str
struct Table: pool str.Buf
Table.close() uses alloc: pool.close()
struct Pair: x,y Table
replace(t,u *Table,flag bool) uses alloc:
 staged=Table{}
 if flag { t.close(); return }
 t.close()
 *t=staged
read(flag bool) uint uses alloc:
 t=Table{}
 u=Table{}
 replace(&t,&u,flag)
 t.pool.len
""", (("E123", 13), ("E123", 14))
    payload = """import std/str
struct Row: pool str.Buf, text str
Row.close() uses alloc: pool.close()
enum Item: Full(Row), Empty
replace(t *Row,src Row) uses alloc:
 t.close(); *t=src
read() uint uses alloc:
 b=str.buf_from("hello")
 r=Row{}
 replace(&r,Row{text=b.as_str()})
 b.push("x")
 r.text[0] as uint
"""
    yield "payload_direct", payload, (("E130", 12),)
    live = payload.replace(' b.push("x")\n', "")
    yield "payload_live", live, ()
    yield "payload_forwarded", payload.replace("read() uint", "put(t *Row,src Row) uses alloc: replace(t,src)\nread() uint").replace(" replace(&r,", " put(&r,"), (("E130", 13),)
    yield "payload_partial", live.replace("*t=src", "if src.text.len!=0: *t=src"), (("E123", 10), ("E123", 11))


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    binaries, mode = parse_compilers(parser)
    (ROOT / "target").mkdir(exist_ok=True)
    total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_close_", dir=ROOT / "target") as directory:
        for group, columns in ((cases(), False), (managed_cases(), True)):
            for name, source, expected in group:
                source_path = Path(directory) / f"{name}.qq"
                source_path.write_text(source)
                for binary in binaries:
                    # The const-receiver control must be rejected by the frontend.
                    rows = check(binary, source_path, columns, frontend_ok=name != "receiver_address")
                    if rows != expected:
                        raise GateError(f"{name} on {binary} produced {rows}, expected {expected}")
                total += len(EXPECTED_LINES) if name == "levels" else 1
    print(f"Pointer close projections {total}/{total} {mode} cases passed")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
