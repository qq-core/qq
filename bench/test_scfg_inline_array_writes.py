#!/usr/bin/env python3
"""Check records with independently borrowed and updated inline array fields."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_indexed_writes import indexed_writes
    from .test_scfg_cutover_gate import check
else:
    from scfg_indexed_writes import indexed_writes
    from test_scfg_cutover_gate import check


ROW = "struct Row: left,right uint[2]\n"


def cases():
    update = """struct Page: words uint[2]
write(pages []Page, i, j uint) uint:
 page=&pages[i]
"""
    # The pointer used to write the array stays live. An earlier view of
    # that storage and a separate pointer to the same row both expire.
    for name, bind, read, rejects in [
        ("writer", "", "page.words[j]", False),
        ("alias", " other=page\n", "other.words[j]", True),
        ("view", " old=page.words[..]\n", "old[j]", True),
    ]:
        source = update + bind + f" page.words[j]+=1\n {read}\n"
        yield "compound_" + name, source, rejects

    def issue(body, field="left", decl=ROW, call="update(i,r)", member=""):
        return f"""{decl}update(i uint,r *Row):
 {body}
read(r *Row,i uint) uint:
 keep=r.{field}[:]
 {call}
 keep[0]{member}
"""

    yield "sibling", issue("r.right[i]=7"), False
    yield "observed", issue("r.left[i]=7"), True
    yield "other_element", issue("r.left[1]=7"), True
    yield "increment", issue("r.right[i]++"), False
    cell = "struct Cell: x uint\nstruct Item: cell Cell\nstruct Row: left,right Item[2]\n"
    for field, rejects in (("left", True), ("right", False)):
        target = f"r.{field}"
        write = f"{target}[i].cell.x=7"
        yield "member_" + field, issue(write, decl=cell, member=".cell.x"), rejects
        inc = f"{target}[:][i].cell.x++"
        yield "slice_" + field, issue(inc, decl=cell, member=".cell.x"), rejects
        helper = cell + f"put(r *Row,i uint): {write}\n"
        relay = issue("put(i=i,r=r)", decl=helper, member=".cell.x")
        yield "forward_" + field, relay, rejects
    borrowed = cell.replace("Item[2]", "[]Item")
    yield "slice_storage", issue("r.left[i].cell.x++", decl=borrowed, member=".cell.x"), True
    branch = "if i==0: r.right[0]=2\n else: "
    yield "both_siblings", issue(branch + "r.right[1]=3"), False
    yield "other_path", issue(branch + "r.left[0]=3"), True
    yield "replacement", issue(branch + "*r=Row{}"), True
    yield "rebound", issue("other=Row{}\n if i==0: r=&other\n r.right[i]=7"), True
    yield "borrowed_storage", issue("r.right[i]=7", decl="struct Row: left,right []uint\n"), True
    yield "loaded_pointer", issue("(*r.link)[i]=7", decl="struct Row: left uint[2],link *uint[2]\n"), True
    nested = "struct Pair: left,right uint[2]\nstruct Row: cell Pair\n"
    yield "nested", issue("r.cell.right[i]=7", "cell.left", nested), False
    relay = nested + "put(p *Pair,i uint): p.right[i]=7\n"
    for name, field, rejects in (("relay", "left", False), ("relay_observed", "right", True)):
        yield name, issue("put(i=i,p=&r.cell)", "cell." + field, relay), rejects
        yield name + "_cast", issue("put((&r.cell) as *Pair,i)", "cell." + field, relay), rejects
        yield name + "_address", issue("(&r.cell).right[i]=7", "cell." + field, nested), rejects
    mixed = relay.replace("cell Pair", "cell Pair,items Pair[2]")
    write = "r.cell.right[i]=7\n put(&r.items[i],i)"
    yield "unresolved_after_store", issue(write, "cell.left", mixed), True
    indirect = relay.replace("cell Pair", "cell Pair,link *Pair")
    yield "forwarded_load", issue("put((&*r.link) as *Pair,i)", "cell.left", indirect), True
    inner = "struct Item: n uint[2]\nstruct Row: left uint[2],right Item[2]\n"
    yield "element_field", issue("r.right[i].n=[7,8]", decl=inner), False
    forwarded = inner + "put(p *Item): p.n=[7,8]\n"
    yield "element_address", issue("put(&r.right[i])", decl=forwarded), True
    for kind, field in (("borrowed", ",text str"), ("owning", "")):
        close = "Item.close() {}" if kind == "owning" else ""
        record = inner.replace("n uint[2]", "n uint[2]" + field) + close + "\n"
        yield kind + "_element", issue("r.right[i].n[0]=7", decl=record), True
    matrix = "struct Row: left uint[2],right uint[2][2]\n"
    yield "matrix", issue("r.right[0][i]=7", decl=matrix), False

    # Assigning a pointer field adds contents to the call argument, without changing the record address.
    linked = "struct Child: n uint\nstruct Row: left,right uint[2],p *Child\n"
    for name, arg in (("input", "r"), ("alias", "a"), ("identity", "&*r")):
        for field, rejects in (("left", False), ("right", True)):
            source = linked + f"""update(i uint,r *Row): r.right[i]=7
read(r *Row,c *Child,i uint) uint:
 if i==0: r.p=c
 a=r
 keep=r.{field}[:]
 update(i,{arg})
 keep[0]
"""
            yield f"content_{name}_{field}", source, rejects

    # Either input can reach the write after rebinding the pointer.
    for source_name in ("r", "s"):
        for field, rejects in (("left", False), ("right", True)):
            source = linked + f"""update(i uint,r *Row): r.right[i]=7
read(r,s *Row,c,d *Child,i uint) uint:
 r.p=c
 s.p=d
 keep={source_name}.{field}[:]
 a=r
 if i==0: a=s
 update(i,a)
 keep[0]
"""
            yield f"rebind_{source_name}_{field}", source, rejects

    # Resolving either pointer must preserve the loan on its slice field.
    for owner in ("a", "b", "other"):
        source = f"""struct View: data []uint
pick(a,b *View,c bool) *View: if c: a else: b
read(a,b,other *View,c bool) uint:
 keep=pick(a,b,c)
 old={owner}.data
 {owner}.data=old[..1]
 keep.data.len
"""
        yield f"returned_view_{owner}", source, owner != "other"

    # Copy the second field out before changing either input.
    for owner in ("a", "b", "other"):
        source = f"""struct View: data []uint
struct Pair: x,y *View
choose(a,b *View,c bool) Pair: if c: Pair{{b,a}} else: Pair{{a,b}}
read(a,b,other *View,c bool) uint:
 pair=choose(a,b,c)
 keep=pair.y
 old={owner}.data
 {owner}.data=old[..1]
 keep.data.len
"""
        yield f"copied_view_{owner}", source, owner != "other"

    # The slot can change without rewriting a pointer saved before the call.
    pointers = """struct Row: left,right uint[2],next *Row
write(i uint,r *Row): r.right[i]=7
bind(r,p *Row): r.next=p
set(dst **Row,p *Row): *dst=p
pick(a *Row) *Row: a
read(r,s,t *Row,i uint) uint:
 r.next=t
 """
    def through(body, selected, loan):
        return pointers + body + f"\n keep={loan}[:]\n write(i,{selected})\n keep[0]\n"

    update = "a=r\n bind(a,s)"
    yield "stored_field", through(update, "r.next", "s.right"), True
    yield "stored_sibling", through(update, "r.next", "s.left"), False
    yield "old_target", through(update, "r.next", "t.right"), False
    saved = "a=pick(r.next)\n r.next=s"
    yield "copied_pointer", through(saved, "a", "t.right"), True
    yield "replaced_pointer", through(saved, "a", "s.right"), False
    conditional = "a=r\n if i==0: set(&a,s)"
    yield "kept_input", through(conditional, "a", "r.right"), True
    yield "new_input", through(conditional, "a", "s.right"), True
    yield "new_sibling", through(conditional, "a", "s.left"), False

    # Source order fixes which pointer was read, even with named arguments.
    order = pointers.replace("read(", """turn(slot **Row,value *Row) uint:
 *slot=value
 0
read(""") + "cell=&r.next\n slot=cell\n"
    for label, action, owner in (
        ("read_first", "write(r=r.next,i=turn(slot,s))", "t"),
        ("read_last", "write(i=turn(slot,s),r=r.next)", "s"),
        ("compound", "pick(r.next).right[0]+=turn(slot,s)", "t"),
    ):
        for loan in ("s", "t"):
            source = order + f" keep={loan}.right[:]\n {action}\n keep[0]\n"
            yield f"{label}_{loan}", source, loan == owner

    # The helper returns the previous field. A wrapper reverses the formal order.
    saved_field = pointers.replace("read(", """prior(old,value *Row) *Row:
 saved=old.next
 old.next=value
 saved
forward(value,r *Row) *Row: prior(old=r,value=value)
read(""") + "a=forward(s,r)\n"
    for name, arg, old in (("saved", "a", True), ("current", "r.next", False)):
        for owner in ("s", "t"):
            source = saved_field + f" keep={owner}.right[:]\n write(i,{arg})\n keep[0]\n"
            yield f"{name}_field_{owner}", source, (owner == "t") == old

    # An incoming pointer can address another pointer, including a field of a record.
    indirect = """struct Row: left,right uint[2]
struct Link: slot **Row
write(i uint,r *Row): r.right[i]=7
read(slot **Row,h *Link,s *Row) uint:
"""
    for label, slot in (("incoming", "slot"), ("member", "h.slot")):
        for field, rejects in (("left", False), ("right", True)):
            source = indirect + f" *{slot}=s\n keep=s.{field}[:]\n (*{slot}).right[0]=1\n keep[0]\n"
            yield f"{label}_slot_{field}", source, rejects

    # A nested assignment changes the child without replacing its parent pointer.
    nested = pointers.replace(" r.next=t", " x=r.next\n x.next=s")
    for name, arg, update in (("chain", "r.next.next", ""), ("saved", "x.next", "r.next=t\n ")):
        for field, rejects in (("left", False), ("right", True)):
            source = nested + update + f"keep=s.{field}[:]\n write(i,{arg})\n keep[0]\n"
            yield f"{name}_child_{field}", source, rejects

    # Both arms initialize the same evaluated pointer. Only the selected record changes.
    branch = pointers + "t.next=r\n "
    for name, body, selected, expected in (
        ("either", "(if i==0: r else: t).next=s", "r.next", "st"),
        ("chosen", "p=if i==0: r else: t\n bind(p,s)", "p.next", "s"),
    ):
        for owner in ("s", "t"):
            source = branch + f"{body}\n keep={owner}.right[:]\n write(i,{selected})\n keep[0]\n"
            yield f"{name}_{owner}", source, owner in expected

    # Saving a value through two pointer loads precedes the second write.
    deep = indirect.replace("slot **Row,h", "slot ***Row,h").replace("s *Row) uint:", "s,t *Row) uint:")
    for owner in ("s", "t"):
        source = deep + f" **slot=s\n p=**slot\n **slot=t\n keep={owner}.right[:]\n write(0,p)\n keep[0]\n"
        yield f"saved_indirect_{owner}", source, owner == "s"

    # A returned pointer can be read after the call. A slice taken before it is stale.
    link = ROW + """struct Link: row *Row
update(i uint,r *Row) *Row:
 r.right[i]=7
 r
read(link *Link,i uint) uint:
"""
    call = " result=update(r=link.row,i=i)\n"
    yield "returned_pointer", link + call + " result.right[0]\n", False
    yield "prior_slice", link + " keep=link.row.right[:]\n" + call + " keep[0]\n", True
    saved = link + call + " keep=result.right[:]\n"
    yield "later_write", saved + " link.row.right=[4,5]\n keep[0]\n", True

    # A result field refers to the argument evaluated before later changes to its source.
    returned = ROW + """struct Ref: item *Row
refresh(r *Row) Ref:
 r.right=[3,4]
 Ref{item=r}
read(h *Ref,r,s *Row) uint:
 h.item=r
 x=refresh(h.item)
 h.item=s
"""
    for name, owner, field, change, rejects in (
        ("old_owner", "r", "right", "=[5,6]", True),
        ("new_owner", "s", "right", "=[5,6]", False),
        ("compound", "x.item", "right", "[0]+=1", True),
        ("sibling", "x.item", "left", "[0]+=1", False),
    ):
        source = returned + f" keep={owner}.{field}[:]\n x.item.right{change}\n keep[0]\n"
        yield "result_" + name, source, rejects

    # A returned child can have the same type as its parent.
    child = """struct Row: left,right uint[2],next *Row
struct Holder: item *Row
find(r *Row) *Row:
 r.right=[3,4]
 r.next
read(h *Holder,r,s *Row) uint:
 r.next=s
 h.item=r
 p=find(h.item)
"""
    for owner, rejects in (("r", False), ("s", True)):
        yield f"child_{owner}", child + f" keep={owner}.right[:]\n p.right[0]+=1\n keep[0]\n", rejects

    # Copy each output field through the local and the forwarding call.
    copied = ROW + """struct Pair: x,y *Row
make(r,s *Row) Pair:
 t=Pair{s,r}
 r.right=[4,5]
 t
wrap(r,s *Row) Pair: make(r,s)
read(r,s *Row) uint:
 p=wrap(r,s)
 keep=r.right[:]
"""
    for field, rejects in (("x", False), ("y", True)):
        yield f"forwarded_{field}", copied + f" p.{field}.right=[5,6]\n keep[0]\n", rejects

    # A branch can return a typed copy or the opposite field order.
    joined = ROW + """struct Pair: x,y *Row
struct Link: item *Row
choose(r,s *Row,f bool) Pair:
 p Pair=Pair{s,r}
 if f: p else: Pair{r,s}
read(h *Link,r,s,t *Row,f bool) uint:
 h.item=r
 pair=choose(h.item,s,f)
 h.item=t
"""
    for owner, rejects in (("r", True), ("s", True), ("t", False)):
        yield f"joined_{owner}", joined + f" keep={owner}.right[:]\n pair.x.right=[3,4]\n keep[0]\n", rejects

    # Replacing an unrelated type preserves the exact old and new targets.
    replace_both = ROW + """struct Other: left uint[2]
struct State: x *Row,y *Other
replace(p *State,x *Row,y *Other) *Row:
 old=p.x
 p.x=x
 p.y=y
 old
read(h *State,r,s *Row,t *Other) uint:
 h.x=r
 old=replace(h,s,t)
 keep=r.right[:]
"""
    for target, rejects in (("h.x", False), ("old", True)):
        yield f"mixed_{target[-1]}", replace_both + f" {target}.right[0]+=1\n keep[0]\n", rejects

    # The other arm keeps its own field. It cannot recover the selected arm's previous field.
    joined = """struct Row: left,right uint[2],next *Row
write(r *Row): r.right[0]=7
read(r,s,t,u,v,w *Row,f,g bool) uint:
 r.next=t
 u.next=w
 v.next=t
 p=if f: r else: u
 p.next=s
"""
    for name, other, owner, rejects in (
        ("different", "v", "w", False), ("possible", "u", "w", True), ("selected", "v", "s", True),
    ):
        source = joined + f" q=if g: {other} else: p\n keep={owner}.right[:]\n write(q.next)\n keep[0]\n"
        yield "joined_" + name, source, rejects

    # Updating the pointee does not store the new pointer in the source slot.
    field_store = """struct Row: left,right uint[2],next *Row
struct Link: item *Row
set(r,t *Row,f bool):
 if f: r.next=t
read(h *Link,r,s,t *Row,f bool) uint:
 r.next=s
 h.item=r
 set(h.item,t,f)
 h.item=t
"""
    for owner, rejects in (("s", True), ("t", True), ("r", False)):
        source = field_store + f" keep={owner}.right[:]\n r.next.right[0]++\n keep[0]\n"
        yield "stored_through_" + owner, source, rejects

    # Overwriting the conditional result must drop both previous possibilities.
    replaced = field_store.replace("r,s,t *Row", "r,s,t,u *Row") + " r.next=u\n"
    for owner in "stu":
        source = replaced + f" keep={owner}.right[:]\n r.next.right[0]++\n keep[0]\n"
        yield "overwritten_" + owner, source, owner == "u"

    # An explicit assignment after a possible store selects a single input.
    for owner in "st":
        source = field_store + f" r.next=t\n keep={owner}.right[:]\n r.next.right[0]++\n keep[0]\n"
        yield "repeated_" + owner, source, owner == "t"

    # A previous write through the argument can change the selected field.
    yield "reassigned_input", """struct Row: next *Row,data uint[2]
replace(a,c *Row): a.next=c
read(a,b,c *Row):
 a.next=b
 keep=a.next.data[:]
 replace(a,c)
 a.next=b
""", True

    # A store through either address can widen a pointer and retain its owner.
    qualified = ROW + """struct Holder: ptr const *Row
wrap(r *Row) Holder: Holder{r}
write(r *Row): r.right[0]=7
read(s,t *Row,c bool) uint:
"""
    for place, init, update, source in (
        ("field", "=Holder{ptr=s}", "p.ptr=t", "a.ptr"),
        ("local", " const *Row=s", "*p=t", "a"),
        ("record", "=Holder{ptr=s}", "*p=wrap(t)", "a.ptr"),
    ):
        setup = f" a{init}\n b{init}\n p=if c: &a else: &b\n {update}\n keep={source}.right[:]\n"
        writes = (("old", "write(s)", True), ("new", "write(t)", True), ("sibling", "t.left[0]=7", False))
        for name, op, rejects in writes:
            yield f"qualified_{place}_{name}", qualified + setup + f" {op}\n keep[0]\n", rejects

    # Widen the loaded pointer, leaving the type of the slot unchanged.
    slot = ROW + """read(p **Row,s,t *Row) uint:
 *p=s
 *p=t
 x const *Row=*p
 keep=x.right[:]
"""
    for name, owner, rejects in (("old", "s", False), ("new", "t", True)):
        yield "loaded_const_" + name, slot + f" {owner}.right[0]=7\n keep[0]\n", rejects

    fields = ",".join(f"f{i}" for i in range(9))
    wide = f"struct Row: left,{fields} uint[2]\n"
    stores = [f"r.f{j}[i]=7" for j in range(9)]
    yield "eight_paths", issue("\n ".join(stores[:-1]), decl=wide), False
    yield "nine_paths", issue("\n ".join(stores), decl=wide), True


def checks():
    for target, owner in (("p", False), ("&local", True)):
        source = f"""struct Cell: count uint
struct Row: items Cell[2]
struct Link: row *Row
struct Map: links Link[1]
mut saved ?*uint=none
Cell.save() uses state: saved=&count
sample(p *Row,i uint) uses state:
 local=Row{{[Cell{{0}},Cell{{1}}]}}
 table=Map{{[Link{{{target}}}]}}
 q=&table
 (*q).links[0].row.items[i].save()
"""
        yield f"receiver_storage_{owner}", source, "E122" if owner else None
    for mode, binding, ptr in (("direct", "", "p"), ("copy", "q=p\n ", "q"), ("result", "", "select(p)")):
        for field in ("west", "east"):
            source = f"""import std/str
struct Pair: west,east str.Buf[2]
select(p *Pair) *Pair: p
sample(p *Pair,i uint) uint uses alloc:
 {binding}v=p.{field}[0].as_str()
 (*{ptr}).west[i].clear()
 v.len
"""
            yield f"receiver_field_{mode}_{field}", source, "E130" if field == "west" else None

    for name, source, rejects in cases():
        yield name, source, "E130" if rejects else None

    link = """struct Box: data uint[2]
struct Row: box Box,next *Row
struct Link: row *Row
set(r,t *Row): r.next=t
write(p *Row): p.box.data[0]++
pair(p,q *Row):
 p.box.data[0]=p.next.box.data[0]
 q.box.data[0]++
read(h *Link,r,s,t,u *Row,f bool) uint:
 r.next=s
 h.row=r
"""
    for owner in "st":
        source = link + f""" set(h.row,t)
 keep=h.row.next.box.data[:]
 write({owner})
 keep[0]
"""
        yield "nested_" + owner, source, "E130" if owner == "t" else None

    # The pointer value changes, while its own field can keep another loan.
    setup = link.replace("f bool) uint:", "f bool):") + " t.next=u\n"
    for owner in "stu":
        source = setup + f" set(h.row,t)\n pair(r.next,{owner})\n"
        yield "loaded_" + owner, source, "E132" if owner != "s" else None
    yield "joined_load", setup + " if f: set(r,t)\n pair(h.row.next,s)\n", "E132"


    # Reading a field into a second input or a local preserves its address.
    row = """struct Leaf: n uint
struct Box: p *Leaf
struct Holder: a,b *Box
change(a,b *Box,r const *Leaf,f bool):
 BODY
read(h *Holder,a,b *Box,x,y,z *Leaf,f bool):
 h.a=a
 h.b=b
 a.p=y
 b.p=x
"""
    for label, body, source in (
        ("redirect", "a.p=b.p\n a.p.n=r.n", "x"),
        ("possible_redirect", "if f: a.p=b.p\n a.p.n=r.n", "y"),
        ("saved_load", "prev=a.p\n a.p=b.p\n prev.n=r.n", "y"),
    ):
        for owner in (source, "y" if label == "redirect" else "z"):
            code = row.replace("BODY", body) + f" change(h.a,h.b,{owner},f)\n"
            yield label + "_" + owner, code, "E132" if owner == source else None


    for mode, body, rejects in (
        ("invoked", "change()", True),
        ("copied", "run=change\n run()", True),
        ("unused", "_=change", False),
    ):
        yield "array_method_" + mode, f"""import std/str
sample(i uint) uint uses alloc:
 use buffers=[str.buf_from("west"),str.buf_from("east")]
 v=buffers[0].as_str()
 change=||: buffers[i].clear()
 {body}
 v.len
""", "E130" if rejects else None

    yield from indexed_writes()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    compiler = parser.parse_args().qq.resolve()
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_inline_arrays_") as folder:
        directory = Path(folder)
        for name, source, code in checks():
            path = directory / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            observed, other, _ = check(compiler, path)
            expected = Counter([(code, len(source.splitlines()), 2)] if code else [])
            if observed != expected or other:
                raise AssertionError((name, expected, observed, other))
            count += 1
    print(f"PASS {count} inline array write cases")


if __name__ == "__main__":
    main()
