#!/usr/bin/env python3
"""Check E132 locations for explicit operands in both compilers."""

import argparse
from dataclasses import dataclass
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NOTE = "conflicting operand here"
SWAP = "swap(a,b *uint):\n t=*a\n *a=*b\n *b=t\nf():\n x=1\n"
RECEIVER = 'import std/str\nf() uses alloc:\n b=str.buf_from("x")\n'
DEFAULT = "set(a,b *uint,n uint=1+2):\n *a=n\n *b=n\nf():\n x=1\n"
SET3 = "set(a,b,c *uint):\n *a=1\n *b=2\n *c=3\nf():\n x=1\n y=2\n"
SET3_DEFAULT = "set(a,b,c *uint,n uint=1+2):\n *a=n\n *b=n\n *c=n\nf():\n x=1\n y=2\n"
FSTRING = ('import std/str\ntouch(b *str.Buf) uint uses alloc:\n b.push("q")\n b.len\n'
           'f() uses alloc:\n b=str.buf_from("x")\n')
SLICE_METHOD = ('struct Counter: n uint\n'
                'Counter.mix(dst []uint,src const []uint,k uint=1) { n++; dst[0]+=src[0]+n+k }\n')
SLICE_CALL = SLICE_METHOD + 'run(a []uint,m uint):\n c=Counter{}\n'
BUF_METHOD = ('import std/str\nstruct Store: count uint\n'
              'Store.put(raw str, out *str.Buf) uses alloc: out.push(raw)\n')
BUF_PAIR = 'check_pair(s *Store) uses alloc:\n b=str.buf_from("ping")\n'
ARENA_MIXED = (
    'import std/mem\nconsume(s str,p *mem.Arena,a,b *uint) uses alloc:\n _=s.len\n p.reset()\n'
    ' *a=1\n *b=2\nf() uses alloc:\n use pool=mem.arena_new(32)\n s=pool.dup("view") ?? ""\n x=1\n'
    ' consume(\n  s,\n  &pool,\n  &x,\n  &x)\n'
)
INDEX_WRITE = 'write(p *uint) uint { *p=7; *p }\n'
RETAINED = """import std/vec
keep(p const *Vec<str>,out *Vec<str>) uses alloc: out.push(p.get(0))
add(a,b const []str,out *Vec<str>) uses alloc:
 out.push(a[0])
 out.push(b[0])
run(p,q const *Vec<str>,out *Vec<str>) uses alloc:
 keep(p,out)
"""
INDEX_LOCALS = 'f():\n a=[1,2]\n v=0\n'
WRAPPER = 'import std/vec\nstruct Ctx: v vec.Vec<uint>\nstruct Holder: ctx *Ctx\n'
VISIT = 'visit(dst *Ctx, h *Holder) uint: dst.v.len + h.ctx.v.len\n'
FIELD = 'f() uses alloc:\n use c=Ctx{v=vec.new<uint>()}\n h=Holder{ctx=&c}\n'
TWO_FIELDS = (
    WRAPPER.replace('ctx *Ctx', 'ctx,other *Ctx') + VISIT
    + 'f() uses alloc:\n use z=Ctx{v=vec.new<uint>()}\n use a=Ctx{v=vec.new<uint>()}\n h=Holder{ctx=&z other=&a}\n'
)


@dataclass(frozen=True)
class Case:
    name: str
    source: str
    owner: str = ""
    primary: tuple[int, int] = (0, 0)
    origin: tuple[int, int] | None = None
    binding: tuple[int, int] | None = None
    address: bool = False


def nested_moves():
    # Taking an owner conflicts with an earlier borrow even if the callee never writes to it.
    part = "struct Part: n uint\nPart.close() {}\n"
    body = part + """struct Bundle: part Part
take(p Part) uint: 1
bundle(b Bundle) uint: 1
pair(p (Part,uint)) uint: 1
items(a Part[1]) uint: 1
group(p const *Part,n uint) {}
main():
 x=Part{1}
"""
    for kind, value in (("call", "take(x)"), ("record", "bundle(Bundle{x})"),
                        ("tuple", "pair((x,1))"), ("array", "items([x])")):
        yield Case(f"nested_move_{kind}", body + f" group(&x,{value})\n", "x", (11, 11), (11, 8))
    yield Case("nested_move_distinct", body + " y=Part{2}\n group(&x,take(y))\n")

    named = part + """struct View: data const []Part
which(a Part[1],b const []Part) uint: b.len
wrapped(w View) uint: w.data.len
pair(a const []Part,n uint) {}
main():
 x=[Part{1}]
 y=[Part{2}]
"""
    yield Case("nested_named_move", named + " pair(x,which(b=y,a=x))\n", "x", (10, 9), (10, 7))
    yield Case("nested_named_view", named + " pair(x,which(b=x,a=y))\n")
    yield Case("nested_record_view", named + " pair(x,wrapped(View{x}))\n")


GROW = """import std/vec
grow(v *Vec<uint>) uint uses alloc { v.push(9); 0 }
main() uses alloc:
 use v=vec.new<uint>()
 v.push(1)
"""

GLOBAL_SHADOW = """mut x uint=5
touch(a,b *uint): *a=*b
f(p bool) uses state:
 q=&x
 x uint=1
 u=if p: &x else: q
"""


def operand_order():
    # The first pointer can conflict with either of the following arguments.
    method = "struct F: x uint\ntouch(a,b,c *uint): *a=*b+*c\nF.show(p bool):\n y=1\n"
    for name, arms in (("field", "&x else: &y"), ("local", "&y else: &x")):
        start = method + f" u=if p: {arms}\n"
        yield Case(name + "_earliest_local", start + " touch(u,&y,&x)\n", "y", (6, 2))
        yield Case(name + "_earliest_field", start + " touch(u,&x,&y)\n", "self", (6, 2))
        yield Case(name + "_later_repeat", start + " touch(u,&y,u)\n", "y", (6, 2))


def mixed_roots():
    touch = "touch(a,b *uint): *a=*b\n"
    method = "struct Pair: x uint\n" + touch + "Pair.show(p bool):\n y=2\n"
    for label, arms in (("field", "&x else: &y"), ("local", "&y else: &x")):
        body = f" u=if p: {arms}\n v=if p: {arms}\n touch(u,v)\n"
        yield Case(label + "_first", method + body, "y", (7, 10), (7, 8), binding=(4, 2))
    yield Case("same_mixed_pointer", method + " u=if p: &y else: &x\n touch(u,u)\n",
               "u", (6, 10), (6, 8), binding=(5, 2))
    # The disjoint fields on a cannot explain the conflict between the two records.
    fields = """struct F: l,r uint
mut zed uint=1
mut alpha uint=2
struct D: l,r *uint
send(a,b D): *a.l=*b.r
check(p bool) uses state:
 a=F{1,2}
 u=if p: &alpha else: &zed
 v=if p: &alpha else: &zed
 send(D{&a.l,u},D{&a.r,v})
"""
    yield Case("disjoint_field_and_global", fields, "alpha", (10, 17), (10, 7))
    wide = "".join(f"mut g{i} uint={i}\n" for i in range(65)) + touch + "f() uses state:\n"
    yield Case("direct_wide_globals", wide + " touch(&g63,&g64)\n")
    yield Case("two_wide_aliases", wide + " x=&g63\n y=&g64\n touch(x,y)\n",
               "global state", (70, 10), (70, 8))
    yield Case("one_precise_global", wide + " x=&g63\n touch(x,&g0)\n", "g0", (69, 10), (69, 8))
    both = wide.replace("f()", "f(p bool)") + " x=&g63\n u=if p: &g9 else: x\n v=if p: &g9 else: &g0\n"
    yield Case("precise_before_wildcard", both + " touch(u,v)\n", "g9", (71, 10), (71, 8))


CASES = (
    Case("store_address", GROW + " v[0]=grow(&v)\n", "v", (6, 7), (6, 2), address=True),
    Case("index_address", GROW + " _=v[grow(&v)]\n", "v", (6, 6), (6, 4), address=True),
    Case("callback_in_store", GROW + " f OwnedFn(uint) uint=move |x| { x }\n v[0]=f(grow(&v))\n",
         "v", (7, 9), (7, 2), address=True),
    Case("updated_address", GROW + " i=grow(&v)\n v[0]=i\n _=v[i]\n"),
    *nested_moves(),
    *mixed_roots(),
    *operand_order(),
    Case("positional", SWAP + " swap(\n  &x,\n  &x)\n", "x", (9, 3), (8, 3), binding=(6, 2)),
    Case("reassigned_through_pointer", SWAP + " x=2\n p=&x\n swap(p,&x)\n", "x", (9, 9), (9, 7), binding=(6, 2)),
    Case("tuple_second_binding", "pair() (uint,uint): (1,2)\n" + SWAP.replace("x=1", "x,y=pair()")
         + " swap(&y,&y)\n", "y", (8, 10), (8, 7), binding=(7, 2)),
    Case("local_and_global_conflict", GLOBAL_SHADOW + " v=if p: &x else: q\n touch(u,v)\n", "x", (8, 10), (8, 8)),
    Case("only_local_conflicts", GLOBAL_SHADOW + " touch(u,&x)\n", "x", (7, 10), (7, 8), binding=(5, 2)),
    Case("pointer_to_shadowed_local",
         "touch(a,b *uint): *a=*b\nf(p bool):\n x=1\n q=&x\n v ?uint=2\n let x=v else: return\n"
         " u=if p: q else: &x\n touch(u,&x)\n", "x", (8, 10), (8, 8), binding=(6, 2)),
    Case("outer_pointer_under_shadow", SWAP + " q=&x\n x uint=2\n swap(q,q)\n",
         "q", (9, 9), (9, 7), binding=(7, 2)),
    Case("only_shared_root_is_hidden", SWAP + " q=&x\n r=&x\n x uint=2\n swap(q,r)\n",
         "x", (10, 9), (10, 7), binding=(6, 2)),
    Case("sibling_shadow", SWAP.replace("f():", "f(p bool):")
         + " q=&x\n if p: x uint=2\n if !p: swap(q,q)\n", "x", (9, 16), (9, 14), binding=(6, 2)),
    Case("initializer_before_shadow", "read(a,b *uint) uint { *a=*b; *a }\n"
         + SWAP + " q=&x\n x uint=read(q,q)\n", "x", (9, 16), (9, 14), binding=(7, 2)),
    Case("pointer_from_captured_field", "struct Link: p *uint\ninvoke(f Fn()): f()\n"
         + SWAP + " box=Link{&x}\n invoke(|| {q=box.p; swap(q,q)})\n", "q", (10, 29), (10, 27), binding=(10, 13)),
    Case("wrapper_with_same_name",
         "struct H: a,b *uint\nuseh(h *H,b *uint): *h.b=*b\nf():\n x=1\n q=&x\n v ?uint=2\n"
         " let x=v else: return\n h=H{q,&x}\n useh(b=h.b,h=&h)\n", "x", (9, 15), (9, 9)),
    Case("reordered_named", SWAP + " swap(\n  b=&x,\n  a=&x)\n", "x", (9, 5), (8, 5), binding=(6, 2)),
    Case("later_named_pair", SET3 + " set(\n  c=&y,\n  b=&x,\n  a=&x)\n", "x", (11, 5), (10, 5), binding=(6, 2)),
    Case("nonadjacent_named_pair", SET3 + " set(\n  c=&x,\n  a=&y,\n  b=&x)\n", "x", (11, 5), (9, 5), binding=(6, 2)),
    Case("literal_slot_before_pair",
         SET3_DEFAULT + " set(c=&y,n=3,b=&x,a=&x)\n", "x", (8, 22), (8, 17), binding=(6, 2)),
    Case("omitted_default_with_unique_pair",
         SET3_DEFAULT + " set(&x,&y,&x)\n", "x", (8, 12), (8, 6), binding=(6, 2)),
    Case("interleaved_literal",
         "set3(a *uint,n uint,b *uint):\n *a=n\n *b=n\nf():\n x=1\n set3(&x,4,&x)\n",
         "x", (6, 12), (6, 7), binding=(5, 2)),
    Case("explicit_receiver", RECEIVER + " b.push(\n  b.as_str())\n", "b", (5, 3), (4, 2), binding=(3, 2)),
    Case("method_slice_source_first", SLICE_CALL + " c.mix(src=a[..m],dst=a[..m])\n", "a", (5, 23), (5, 12)),
    Case("method_slice_destination_first", SLICE_CALL + " c.mix(dst=a[..m],src=a[..m])\n", "a", (5, 23), (5, 12)),
    Case("method_slice_after_named_scalar",
         SLICE_CALL + " c.mix(k=m,src=a[..m],dst=a[..m])\n", "a", (5, 27), (5, 16)),
    Case("method_slice_around_named_scalar",
         SLICE_CALL.replace("k uint=1)", "k uint=1,weight uint=1+2)").replace("+n+k", "+n+k+weight")
         + " c.mix(\n  dst=a[..m],\n  k=m,\n  src=a[..m])\n", "a", (8, 7), (6, 7)),
    Case("method_slice_third_view",
         "struct Counter: n uint\nCounter.mix(dst []uint,src const []uint,tap const []uint) { n++; dst[0]+=src[0]+tap[0]+n }\n"
         "run(a,b []uint,m uint):\n c=Counter{}\n c.mix(src=a[..m],tap=b[..m],dst=a[..m])\n", "a", (5, 2)),
    Case("method_disjoint_slices", SLICE_CALL + " c.mix(src=a[m..],dst=a[..m])\n"),
    Case("method_slice_receiver_conflict",
         "struct Holder: data bytes\nHolder.mix(x,y bytes): data[0]+=x[0]+y[0]\n"
         "run(a,b bytes,m uint):\n h=Holder{a}\n h.mix(a[..m],b[..m])\n", "a", (5, 2)),
    Case("method_slice_implicit_receiver",
         SLICE_METHOD + "Counter.run(a []uint,m uint): mix(src=a[..m],dst=a[..m])\n", "a", (3, 31)),
    Case("method_slice_mutating_bound", "step(p *uint) uint { *p+=1; *p }\n" + SLICE_CALL
         + " c.mix(src=a[..step(&m)],dst=a[..m])\n", "a", (6, 2)),
    Case("method_view_and_address", BUF_METHOD + BUF_PAIR + ' s.put(b.as_str(), &b)\n', "b", (6, 20), (6, 8), binding=(5, 2)),
    Case("method_view_and_address_named",
         BUF_METHOD + BUF_PAIR + ' s.put(out=&b, raw=b.as_str())\n', "b", (6, 20), (6, 12), binding=(5, 2)),
    Case("method_free_view_and_address",
         BUF_METHOD + 'view(b const *str.Buf) str: b.as_str()\n' + BUF_PAIR
         + ' s.put(view(&b), &b)\n', "b", (7, 18), (7, 8), binding=(6, 2)),
    Case("method_pointer_pair_with_default",
         'struct Store: n uint\nStore.put(out *uint, source const *uint, k uint=1+2): *out=*source+k\n'
         'test_pair(s *Store,p *uint): s.put(p,p)\n', "p", (3, 38), (3, 36)),
    Case("method_address_with_nested_write",
         BUF_METHOD + 'choose(b *str.Buf) uint uses alloc:\n b.push("x")\n 0\n' + BUF_PAIR
         + ' slots=[str.buf_new()]\n s.put(b.as_str(), &slots[choose(&b)])\n', "b", (10, 2)),
    Case("method_view_and_distinct_address",
         BUF_METHOD + BUF_PAIR + ' out=str.buf_new()\n s.put(b.as_str(), &out)\n'),
    Case("omitted_computed_default", DEFAULT + " set(&x,&x)\n", "x", (6, 9), (6, 6), binding=(5, 2)),
    Case("retained_view", RETAINED + " add(p.as_const_slice(),q.as_const_slice(),out)\n", "p", (8, 44), (8, 6)),
    Case("retained_later", RETAINED + " add(q.as_const_slice(),p.as_const_slice(),out)\n", "p", (8, 44), (8, 25)),
    Case("retained_named_writer_first", RETAINED + " add(out=out,b=q.as_const_slice(),a=p.as_const_slice())\n",
         "p", (8, 37), (8, 10)),
    Case("transfer_and_views",
         'import std/str\ntake(x str.Buf,s,t str) byte uses alloc { x.close(); s[0]+t[0] }\n'
         'f(t str) byte uses alloc:\n x=str.repeat("a",1)\n s=x.as_str()\n take(s=s,t=t,x=x)\n', "x", (6, 2)),
    Case("retained_twice", RETAINED + " add(p.as_const_slice(),p.as_const_slice(),out)\n", "p", (8, 2)),
    Case("explicit_computed_operand", DEFAULT + " set(&x,&x,1+2)\n", "x", (6, 9), (6, 6), binding=(5, 2)),
    Case("named_calculation", DEFAULT + " set(b=&x,n=(2+1)*3 as uint,a=&x)\n",
         "x", (6, 31), (6, 8), binding=(5, 2)),
    Case("calculation_reads_storage", DEFAULT + " set(&x,&x,x+1)\n", "x", (6, 2)),
    Case("ambiguous_pair",
         "set3(a,b,c *uint):\n *a=1\n *b=2\n *c=3\nf():\n x=1\n set3(&x,&x,&x)\n",
         "x", (7, 2)),
    Case("two_repeated_addresses",
         "set4(a,b,c,d *uint):\n *a=1\n *b=2\n *c=3\n *d=4\nf():\n x=1\n y=2\n set4(&x,&y,&x,&y)\n",
         "x", (9, 2)),
    Case("implicit_receiver", "struct Box: n uint\nBox.copy(p *uint): n=*p\nBox.run(): copy(&n)\n",
         "self", (3, 12)),
    Case("formatted_push", FSTRING + ' b.push(f"{touch(&b)}")\n', "b", (7, 2)),
    Case("detached_formatted_push", FSTRING + ' s=f"{touch(&b)}"\n b.push(s.as_str())\n'),
    Case("synthetic_global_operand",
         "mut G uint=0\nset(a,b *uint) uses state:\n G++\n *a=G\n *b=G\nf() uses state:\n x=1\n set(&x,&x)\n",
         "x", (8, 2)),
    Case("arena_before_direct", ARENA_MIXED, "pool", (11, 2)),
    Case("arena_append_before_direct", ARENA_MIXED.replace("p.reset()", '_=p.dup("more")'), "x", (11, 2)),
    Case("indexed_read_before_direct",
         INDEX_WRITE + "consume(n uint,x *uint,m uint,y *uint) { *x=n; *y=m }\n" + INDEX_LOCALS +
         " consume(a[0],&v,write(&a[0]),&v)\n", "a", (6, 18), (6, 10)),
    Case("named_indexed_read_before_direct",
         INDEX_WRITE + "consume(x,y *uint,m,n uint) { *x=n; *y=m }\n" + INDEX_LOCALS +
         " consume(n=a[0],y=&v,m=write(&a[0]),x=&v)\n", "a", (6, 24), (6, 12)),
    Case("indexed_mutation_written_before_read",
         INDEX_WRITE + "consume(m uint,x *uint,n uint,y *uint) { *x=n; *y=m }\n" + INDEX_LOCALS +
         " consume(write(&a[0]),&v,a[0],&v)\n", "v", (6, 2)),
    Case("indexed_read_without_direct_conflict",
         INDEX_WRITE + "consume(n uint,x *uint,m uint,y *uint) { *x=n; *y=m }\n" + INDEX_LOCALS +
         " w=0\n consume(\n  a[0],&v,\n  write(&a[0]),&w)\n", "a", (9, 3), (8, 3)),
    Case("indexed_read_ambiguous",
         INDEX_WRITE + "consume(n uint,x *uint,m,k uint): *x=n+m+k\n" + INDEX_LOCALS +
         " consume(a[0],&v,write(&a[0]),a[0])\n", "a", (6, 2)),
    Case("stored_pointer", WRAPPER + VISIT + FIELD + ' _=visit(h.ctx,&h)\n', "c", (8, 16), (8, 10), binding=(6, 2)),
    Case("other_stored_pointer", TWO_FIELDS + ' _=visit(h.other,&h)\n', "a", (9, 18), (9, 10), binding=(7, 2)),
    Case("indirect_stored_pointer", WRAPPER + VISIT + FIELD + ' p=&h\n _=visit(p.ctx,p)\n', "c", (9, 16), (9, 10), binding=(6, 2)),
    Case("repeated_stored_pointer", WRAPPER + 'visit(a,b *Ctx) uint: a.v.len + b.v.len\n' + FIELD
         + ' _=visit(h.ctx,h.ctx)\n', "c", (8, 16), (8, 10), binding=(6, 2)),
    Case("named_stored_pointer", WRAPPER + VISIT + FIELD + ' _=visit(dst=h.ctx,h=&h)\n', "c", (8, 22), (8, 14), binding=(6, 2)),
    Case("named_wrapper_first", WRAPPER + VISIT + FIELD + ' _=visit(h=&h,dst=h.ctx)\n', "h", (8, 19), (8, 12), binding=(7, 2)),
    Case("caller_owned_pointer", WRAPPER + VISIT + 'f(h *Holder):\n _=visit(h.ctx,h)\n', "h", (6, 16), (6, 10)),
    Case("shared_stored_pointer", WRAPPER + VISIT.replace(' *', ' const *') + FIELD + ' _=visit(h.ctx,&h)\n'),
    Case("distinct_places", SWAP + " y=2\n swap(&x,&y)\n"),
    Case("separate_named_addresses", SET3 + " z=3\n set(c=&z,a=&x,b=&y)\n"),
    Case("named_mutable_slot",
         "set(a const *uint,n uint,b *uint): *b=*a+n\nf():\n x=1\n set(b=&x,a=&x,n=3)\n",
         "x", (4, 13), (4, 8), binding=(3, 2)),
    Case("implicit_scalar_field",
         "struct Pair: x uint\nset(a const *uint,n uint,b *uint): *b=*a+n\nPair.show():\n set(b=&x,n=3,a=&x)\n",
         "self", (4, 17), (4, 8)),
    Case("separate_owner", RECEIVER + ' other=str.buf_from("y")\n b.push(other.as_str())\n'),
)


# Keep the call as the cutover primary while pointing to the two written operands.
CUTOVER_CALLS = {
    "explicit_receiver": 4, "formatted_push": 7,
    "later_named_pair": 8, "nonadjacent_named_pair": 8, "literal_slot_before_pair": 8,
    "omitted_default_with_unique_pair": 8,
    "named_calculation": 6, "calculation_reads_storage": 6,
    "ambiguous_pair": 7, "two_repeated_addresses": 9, "explicit_computed_operand": 6,
    "named_mutable_slot": 4, "implicit_scalar_field": 4, "interleaved_literal": 6, "omitted_computed_default": 6,
}


def field_literal_calls(driver, directory):
    from test_diag_display_columns import run
    name = "fields.qq"
    source = """struct Row: x uint
set(a,b *uint,n uint=3): *a=*b+n
add(a,b *uint,n uint=1+2): *a=*b+n
f(r Row):
 set(&r.x,&r.x)
 set(b=&r.x,n=3,a=&r.x)
 add(&r.x,&r.x)
 set(&r.x,&r.x,r.x)
"""
    (directory / name).write_text(source, encoding="utf-8")
    result = run(driver, directory, name, "--safety-cfg-cutover", "--json")
    report = json.loads(result.stdout)
    rows = report["errors"]
    if [(r["code"], r["line"], r["col"]) for r in rows] != [("E132", i, 2) for i in range(5, 9)]:
        raise AssertionError(report)
    for row in rows:
        i = row["line"]
        expected = [("conflict_op", i, 2)]
        if i < 7:
            call = source.splitlines()[i - 1]
            expected = [("owner_created", 4, 3), ("borrow_origin", i, call.index("&") + 1),
                        ("conflict_op", i, call.rindex("&") + 1)]
        if row["timeline"] != [dict(kind=k, file=name, line=l, col=c) for k, l, c in expected]:
            raise AssertionError(row)


def check_receiver_owner(driver, directory):
    from diag_ownership_help import ALIAS, ALIAS_FALLBACK
    from test_diag_display_columns import run
    record = "struct Row: n uint\n"
    global_write = "mut G uint=0\n" + record
    with_default = record + "Row.put(a *uint,k uint=3): *a=k\nf():\n r=Row{4}\n"
    rows = record + "struct Box: row Row\nstep(p *uint) uint { *p=1; 0 }\nRow.put"
    indexed = "\nf():\n rows=[Box{Row{4}}]\n"
    variable = with_default.replace("f():", "f(k uint):")
    pair = record + "Row.put(a,b *uint): *a=*b\nf():\n r=Row{4}\n x=4\n"
    for source, line, owner, *operand in (
        (with_default + " r.put(&r.n,3)\n", 5, 4, "&r.n"),
        (with_default + " r.put(&r.n)\n", 5, 4, "&r.n"),
        (with_default + " r.put(k=3,a=&r.n)\n", 5, 4, "&r.n"),
        (variable + " r.put(&r.n,k)\n", 5, 4),
        (variable + " r.put(k=k,a=&r.n)\n", 5, 4),
        (with_default.replace("k uint=3", "k uint=1+2") + " r.put(&r.n)\n", 5, 4),
        (rows + "(a *uint): *a=n" + indexed + " x=0\n rows[step(&x)].row.put(&x)\n", 8, None),
        (rows + "(v uint): n=v" + indexed + " rows[0].row.put(step(&rows[0].row.n))\n", 7, 6, "step("),
        (record + "struct Holder: row Row,cells [1]uint\nstep(p *uint) uint { *p=1; 0 }\n"
         "Row.put(a,b uint): n=a+b\nf():\n h=Holder{Row{4},[0]}\n h.row.put(h.cells[0],step(&h.cells[0]))\n", 7, None),
        (pair + " r.put(&r.n,&x)\n", 6, 4),
        (pair + " r.put(&x,&r.n)\n", 6, 4),
        (pair + " r.put(&x,&x)\n", 6, None),
        (record + "Row.put(a,b *uint): *a=*b\nRow.invoke():\n x=4\n put(&x,&x)\n", 5, None),
        (record + "mut G Row=Row{1}\nRow.put(a,b *uint): *a=*b\nf() uses state:\n x=4\n G.put(&x,&x)\n", 6, None),
        (global_write + "Row.write(a const *uint) uses state: G=*a\nf() uses state:\n r=Row{4}\n r.write(&G)\n",
         6, None),
        (global_write + "Row.write(a const *uint,k uint) uses state: G=*a+k\nf() uses state:\n"
         " r=Row{4}\n r.write(&G,3)\n", 6, None),
        ("struct Ptr: p *uint\nPtr.put(a,b *uint): *a=*b\nf():\n x=4\n y=4\n p=Ptr{&y}\n p.put(&x,&x)\n", 7, None),
        (record + "Row.put(a,b,c,d *uint) { *a=*b; *c=*d }\nf():\n r=Row{4}\n x=4\n y=5\n r.put(&x,&x,&y,&y)\n",
         7, None),
        (RECEIVER + " b.push(b.as_str())\n", 4, 3, "b.as_str()"),
    ):
        name = "receiver.qq"
        (directory / name).write_text(source, encoding="utf-8")
        check = run(driver, directory, name, "--safety-cfg-cutover", "--json")
        report = json.loads(check.stdout)
        row, = report["errors"]
        expected = [{"kind": "conflict_op", "file": name, "line": line, "col": 2}]
        if operand:
            col = source.splitlines()[line - 1].index(operand[0]) + 1
            expected[0]["col"] = col
            expected.insert(0, dict(kind="borrow_origin", file=name, line=line, col=2))
        if owner:
            expected.insert(0, {"kind": "owner_created", "file": name, "line": owner, "col": 2})
        evidence = report["safety_cfg_cutover"]
        if (not evidence["complete"] or evidence["legacy_safety_runs"] or row["timeline"] != expected
                or (row["code"], row["line"], row["col"]) != ("E132", line, 2)
                or row.get("help") != (ALIAS if operand else ALIAS_FALLBACK)):
            raise AssertionError((source, row, expected))


def check(driver, directory, case):
    filename = "main.qq"
    (directory / filename).write_text(case.source, encoding="utf-8")

    def run(*flags):
        return subprocess.run([driver, "check", "--no-cache", *flags, filename], cwd=directory, text=True,
                              env={"QQ_STD": str(ROOT / "std")}, capture_output=True, timeout=30)

    result = run("--json")
    report = json.loads(result.stdout)
    errors = report.get("errors", [])
    if not (result.returncode == len(errors) == int(bool(case.owner))):
        raise AssertionError((case.name, report, result.stderr))
    if not (report["ok"] == (not case.owner)):
        raise AssertionError((case.name, report))
    if not errors:
        return
    row, = errors
    expected = {"code": "E132", "file": filename, "line": case.primary[0], "col": case.primary[1],
                "msg": f"cannot borrow '{case.owner}' as mutable while also borrowed in the same call"}
    note = "address needed here" if case.address else NOTE
    if case.address:
        expected["msg"] = f"cannot mutate '{case.owner}' while its address is needed for indexing or assignment"
    if case.origin:
        expected["origin"] = {"file": filename, "line": case.origin[0], "col": case.origin[1],
                              "reason": note, "chain": []}
    if case.binding:
        expected["binding"] = {"file": filename, "line": case.binding[0], "col": case.binding[1]}
    from diag_ownership_help import ALIAS, ALIAS_FALLBACK
    expected["help"] = ALIAS if case.origin else ALIAS_FALLBACK
    if case.address:
        expected["help"] = (
            "if order permits, mutate first. Save the result, then index or assign through the owner"
        )
    timeline = row.pop("timeline")
    def event(kind, point):
        return {"kind": kind, "file": filename, "line": point[0], "col": point[1]}

    tail = [event("conflict_op", case.primary)]
    if case.origin:
        tail.insert(0, event("borrow_origin", case.origin))
    if timeline[0]["kind"] == "owner_created":
        owner = timeline[0]
        if not (owner["file"] == filename and 0 < owner["line"] <= case.primary[0] and owner["col"] > 0):
            raise AssertionError(owner)
        timeline = timeline[1:]
    if not (timeline == tail):
        raise AssertionError((case.name, timeline, tail))
    call = CUTOVER_CALLS.get(case.name)
    if call:
        cut = run("--json", "--safety-cfg-cutover")
        data = json.loads(cut.stdout)
        actual, = data["errors"]
        sites = actual["timeline"]
        if sites[0]["kind"] == "owner_created":
            sites = sites[1:]
        evidence = data["safety_cfg_cutover"]
        if (cut.returncode != 1 or evidence["legacy_safety_runs"] or not evidence["complete"]
                or sites != tail or actual.get("help") != expected["help"]
                or (actual["code"], actual["line"], actual["col"]) != ("E132", call, 2)):
            raise AssertionError((case.name, tail, actual))
    row.pop("level", None)
    if not (row == expected):
        raise AssertionError((case.name, row, expected))
    plain = run()
    text = plain.stdout + plain.stderr
    if not (plain.returncode == 1 and f"{filename}:{case.primary[0]}:{case.primary[1]}:" in text):
        raise AssertionError(text)
    if text.splitlines().count("help: " + expected["help"]) != 1:
        raise AssertionError((case.name, text))
    declared = [line for line in text.splitlines() if line.endswith(": note: local declared here")]
    if declared != ([f"{filename}:{case.binding[0]}:{case.binding[1]}: note: local declared here"] if case.binding else []):
        raise AssertionError((case.name, text))
    if case.origin:
        if not (f"{filename}:{case.origin[0]}:{case.origin[1]}: note: {note}" in text):
            raise AssertionError(text)
    else:
        if not (NOTE not in text):
            raise AssertionError(text)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-e132-", dir=Path.cwd()) as temp:
        folder = Path(temp)
        for driver in (args.qqc.resolve(), args.qq.resolve()):
            field_literal_calls(driver, folder)
            check_receiver_owner(driver, folder)
            for case in CASES:
                check(driver, folder, case)
    print(f"PASS {len(CASES)} E132 location and repair cases in both compilers")


if __name__ == "__main__":
    main()
