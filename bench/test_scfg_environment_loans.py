# SPDX-License-Identifier: Apache-2.0
"""Check overlap between captured or receiver storage and its visible arguments."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

from scfg_test_args import matching_results, parse_compilers
from test_scfg_cutover_gate import ROOT, check


def cases():
    pair = """struct Pair: first,second *uint
run(take bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 p=Pair{&a,&b}
"""
    for label, setup, body, hits in (
        ("select", "", "*p.first", "a"),
        ("before", " p.first=&c\n", "*p.first", "c"),
        ("join", " if take: p.first=&c\n", "*p.first", "ac"),
        ("inside", "", "p.first=p.second; *p.first", "b"),
    ):
        prefix = pair + setup + " read Fn(*uint) uint = |out| { *out=8; " + body + " }\n"
        for arg in "abc":
            yield label + arg, prefix, f" read(&{arg})", arg in hits

    after = pair + """ read Fn(*uint) uint = |out| { *out=9; *p.first }
 next=read
"""
    for arg in "ac":
        yield "copy" + arg, after, f" next(&{arg})", arg == "a"

    views = """run() uint:
 a=[1 as uint,2]
 b=[3 as uint,4]
 view=a[:]
 save Fn(const *uint) uint = |src| { view[0]=9; *src }
"""
    for arg in "ab":
        yield "view" + arg, views, f" save(&{arg}[0])", arg == "a"

    read = pair + """ read Fn(*uint) uint = |out| *out+*p.first
"""
    yield "both_read", read, " read(&a)", False

    for label, mode, body, hits in (
        ("send", "*uint", "*x=4; *first", "a"),
        ("take", "const *uint", "*first=5; *x", "a"),
        ("redirect", "const *uint", "first=second; *first=5; *x", "b"),
        ("inspect", "const *uint", "*x+*first", ""),
    ):
        setup = f"""iface Task: apply(x {mode}) uint
struct Pair: first,second *uint
Pair.apply(x {mode}) uint:
 {body}
run() uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 p=Pair{{&a,&b}}
 action Task=&p
"""
        for arg in "abc":
            yield label + arg, setup, f" action.apply(&{arg})", arg in hits

    # A reassigned argument can write through the receiver.
    redirect = """iface Task: apply(dst *uint,src const *uint) uint
struct Pair: first,second *uint
Pair.apply(dst *uint,src const *uint) uint:
 dst=first
 *dst=4
 *src
run() uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 p=Pair{&a,&b}
 action Task=&p
"""
    for arg in "ab":
        yield "rebound_" + arg, redirect, f" action.apply(&c,&{arg})", arg == "a"

    # A loop following a conditional rebind must cover both targets.
    for label, body, hits in (
        ("stable", "for i..2: *p.first=7", "a"),
        ("changed", "if take {p.first=p.second}; for i..2 { *p.first=7; break }", "ab"),
    ):
        prefix = pair + " save Fn(const *uint) uint=|src| { " + body + "; *src }\n"
        for arg in "abc":
            yield label + arg, prefix, f" save(&{arg})", arg in hits

    # A helper still writes through the selected pointer, including after a copy.
    for label, body in (("direct", "*node.ptr=4"), ("helper", "update(node)"), ("saved", "q=node; update(q)")):
        setup = f"""struct Node: ptr *uint
struct Selection: node *Node
iface Task: apply(src const *uint) uint
update(n *Node): *n.ptr=4
Selection.apply(src const *uint) uint {{ {body}; *src }}
probe() uint:
 a=1 as uint
 b=2 as uint
 n=Node{{&a}}
 picked=Selection{{&n}}
 tally Task=&picked
"""
        for key in "ab":
            yield "nested_" + label + key, setup, f" tally.apply(&{key})", key == "a"

    # Returned records can carry the pointer loans on the enclosing value.
    record = """struct Node: ptr *uint
struct Pair: left,right Node
make(a,b *uint) Pair: Pair{Node{a},Node{b}}
update(n *Node): *n.ptr=4
probe(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
"""
    for label, init, controls in (("local", "Pair{Node{&a},Node{&b}}", "ab"), ("returned", "make(&a,&b)", "ac")):
        prefix = record + f""" row={init}
 node=&row.left
 step Fn(const *uint) uint=|src| {{ update(node); *src }}
"""
        for key in controls:
            yield "record_" + label + key, prefix, f" step(&{key})", key == "a"

    # The field binding on one branch cannot replace the enclosing loans on the other.
    joined = record + """ d=4 as uint
 row=make(&a,&b)
 if flag: row.left=Node{&c}
 node=&row.left
 step Fn(const *uint) uint=|src| { *node.ptr=4; *src }
"""
    for key in "acd":
        yield "joined_" + key, joined, f" step(&{key})", key != "d"

    # A branch that leaves a returned aggregate intact still supplies the original field.
    branches = """struct Row: head,tail []uint
make(a,b []uint) Row: Row{a,b}
probe(flag,other bool) uint:
 a=[1 as uint,2]
 b=[2 as uint,3]
 c=[3 as uint,4]
 d=[4 as uint,5]
 row=make(a[..],b[..])
"""
    for mode, body, hits in (
        ("complete", "if flag: row.head=c[..]\n else: row.head=d[..]", "cd"),
        ("partial", "if other:\n  if flag: row.head=c[..]\n  else: row.head=d[..]", "acd"),
        ("shared", "if flag: row=Row{c[..],a[..]}", "ac"),
    ):
        setup = branches + f" {body}\n" + " step Fn([]uint) uint=|v| { v[0]=4; row.head[0] }\n"
        for key in "acd":
            yield "branches_" + mode + key, setup, f" step({key}[..])", key in hits

    # An indirect write in a loop uses the summary. Replacing the sibling
    # cannot prove that the selected field was replaced on both paths.
    loop = """struct Row: left,right *uint
make(a,b *uint) Row:
 r=Row{a,b}
 r
iface Edit: apply(v const *uint) uint
Row.apply(v const *uint) uint:
 for i..1 { p=left; *p=7 }
 *v
probe(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 d=4 as uint
 e=5 as uint
 r=make(&a,&b)
 r.right=&e
 if flag: r.left=&c
 action Edit=&r
"""
    for key in "acd":
        yield "loop_" + key, loop, f" action.apply(&{key})", key != "d"

    # Joining an unchanged field must preserve its match with the record loan.
    sibling = """import std/str
struct Row: item *str.Buf, count uint
probe(flag bool) uint uses alloc:
 x=str.buf_new()
 r=Row{&x,1}
 y=0
 if flag: y+=1
 x.close()
"""
    yield "joined_sibling", sibling, " r.count", False

    # Each implementation writes a different argument.
    choices = """iface Action: update(x,y *uint) uint
struct Left: held *uint
struct Right: held *uint
Left.update(x,y *uint) uint { *x=1; *held+*y }
Right.update(x,y *uint) uint { *y=1; *held+*x }
run(choose bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 l=Left{&a}
 r=Right{&b}
 op Action=&l
 if choose: op=&r
"""
    for args, overlap in (("a,c", True), ("c,b", True), ("b,c", False), ("c,a", False)):
        yield "choice" + args.replace(",", ""), choices, " op.update(&" + args.replace(",", ",&") + ")", overlap

    parcel = """struct Parcel: mark uint
Parcel.close() {}
run() uint:
 left=Parcel{1}
 right=Parcel{2}
 value Fn(Parcel) uint = |item| left.mark+item.mark
"""
    for name in ("left", "right"):
        yield "owner_" + name, parcel, f" value({name})", name == "left"

    # The hidden environment and the final written argument both use wide slots.
    types = ",".join(["uint"] * 63 + ["*uint"])
    names = ",".join([f"p{i}" for i in range(63)] + ["out"])
    values = "1," * 63
    wide = f"""run() uint:
 a=4 as uint
 b=5 as uint
 ref=&a
 apply Fn({types}) uint = |{names}| {{ *out=1; *ref }}
"""
    for arg in "ab":
        yield "wide_" + arg, wide, f" apply({values}&{arg})", arg == "a"

    helper = """struct Task: action Fn(*uint) uint,data *uint
run() uint:
 count=2 as uint
 ref=&count
 step Fn(*uint) uint = |arg| { *arg=3; *ref }
 relay(Task{step,&count})
relay(t Task) uint:
"""
    yield "relay", helper, " t.action(t.data)", True

    pointers = """struct Node: count uint
struct Selection: old,next *Node
bump(n *Node): n.count++
probe(change bool) uint:
 a=Node{}
 b=Node{}
 picked=Selection{&a,&b}
"""
    for label, body, hits in (
        ("copy_first", "q=picked.old;picked.old=picked.next;bump(q)", "a"),
        ("copy_last", "picked.old=picked.next;q=picked.old;bump(q)", "b"),
        ("copy_choice", "q=picked.old;if change {q=picked.next};q.count++", "ab"),
    ):
        prefix = pointers + f" tally Fn(const *Node) uint=|v|{{{body};v.count}}\n"
        for key in "ab":
            yield label + key, prefix, f" tally(&{key})", key in hits

    slices = """struct Row: old,next []uint
touch(r []uint): r[0]=1
probe() uint:
 a=[2 as uint]
 b=[3 as uint]
 row=Row{a[..],b[..]}
 tally Fn(const []uint) uint=|v|{row.old=row.next;q=row.old;touch(q);v[0]}
"""
    for key in "ab":
        yield "saved_slice_" + key, slices, f" tally({key}[..])", key == "b"

    # A conditional field copy can redirect the write through another node.
    prefix = """struct Node: ptr *uint
struct Pair: first,second *Node
iface Task: apply(x const *uint,redirect,write bool) uint
Pair.apply(x const *uint,redirect,write bool) uint:
 if redirect: first=second
 match write:
  true: *first.ptr=7
  _: {}
 *x
run(redirect,write bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 left=Node{&a}
 right=Node{&b}
 pair=Pair{&left,&right}
 action Task=&pair
"""
    for key in "abc":
        yield "redirect_node_" + key, prefix, f" action.apply(&{key},redirect,write)", key in "ab"

    # A pointer copy keeps its old target. Updating the descriptor alone leaves the pointee untouched.
    for label, ty, body, call, hits in (
        ("double", "**uint", "**dst=7", "&slot", "a"),
        ("visible", "*Pair", "*dst.left=7", "&pair", "a"),
        ("by_value", "Pair", "*dst.left=7", "pair", "a"),
        ("visible_copy", "*Pair", "q=dst.left;dst.left=dst.right;*q=7", "&pair", "a"),
        ("visible_set", "*Pair", "dst.left=dst.right", "&pair", ""),
        ("visible_helper", "*Row", "update(dst.item)", "&row", "b"),
        ("visible_value", "Row", "*dst.item.left=7", "row", "a"),
    ):
        for key in "ab":
            prefix = f"""struct Pair: left,right *uint
struct Row: item *Pair
update(p *Pair): *p.right=7
probe() uint:
 a=1 as uint
 b=2 as uint
 pair=Pair{{&a,&b}}
 row=Row{{&pair}}
 slot=&a
 view=&{key}
 go Fn({ty}) uint=|dst| {{ {body}; *view }}
"""
            yield label + key, prefix, f" go({call})", key in hits

    # Copying from another capture changes the target at the next store.
    prefix = """struct Row: first,second *uint
run() uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 p=&a
 row=Row{&b,&c}
 step Fn(const *uint) uint=|src| { p=row.first; *p=7; *src }
"""
    for key in "abc":
        yield "other_capture_" + key, prefix, f" step(&{key})", key == "b"

    # A match can write an inline field, a nested pointer or a saved local.
    for name, fields, start, assign, write, actuals, hit in (
        ("scalar", "x,y uint", "Pair{1,2}", "", "x=7", ("row.x", "row.y"), "row.x"),
        ("nested", "dst,src Node", "Pair{left,right}", "dst.ptr=src.ptr", "*dst.ptr=7", "abc", "b"),
        ("saved", "first,second *Node", "Pair{&left,&right}", "q=second", "*q.ptr=7", "abc", "b"),
    ):
        prefix = f"""struct Node: ptr *uint
struct Pair: {fields}
iface Act: run(s const *uint,flag bool) uint
Pair.run(s const *uint,flag bool) uint:
 {assign}
 match flag:
  true: {write}
  _: {{}}
 *s
probe(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 left=Node{{&a}}
 right=Node{{&b}}
 row={start}
 t Act=&row
"""
        for key in actuals:
            yield "match_" + name + key, prefix, f" t.run(&{key},flag)", key == hit

    # A by-value parameter can carry a pointer copied from the receiver.
    prefix = """struct Node: ptr *uint
struct Pair: first,second *uint
iface Act: run(tmp Node,s const *uint) uint
Pair.run(tmp Node,s const *uint) uint:
 tmp.ptr=first
 *tmp.ptr=7
 *s
probe() uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 row=Pair{&a,&b}
 t Act=&row
 tmp=Node{&c}
"""
    for key in "ab":
        yield "parameter_copy_" + key, prefix, f" t.run(tmp,&{key})", key == "a"

    # A helper can change its own record copy or the caller's actual record.
    for name, arg, body, hit in (
        ("private", "pair", "copy(v); *v.x=7", "a"),
        ("local", "pair", "q=v; q.x=q.y; *v.x=7", "a"),
        ("inside", "pair", "if flag { v.x=v.y; *v.x=7 }", "b"),
        ("after", "pair", "if flag { v.x=v.y }; *v.x=7", "ab"),
        ("shared", "&pair", "change(v); *v.x=7", "b"),
    ):
        ty = "*Pair" if arg == "&pair" else "Pair"
        for key in "ab":
            prefix = f"""struct Pair: x,y *uint
copy(v Pair): v.x=v.y
change(v *Pair): v.x=v.y
run(flag bool) uint:
 a=1 as uint
 b=2 as uint
 pair=Pair{{&a,&b}}
 s=&{key}
 f Fn({ty}) uint=|v| {{ {body}; *s }}
"""
            yield name + "_binding_" + key, prefix, f" f({arg})", key in hit

    # Each helper invocation owns its parameter bindings, including calls made while evaluating arguments.
    for key in "cd":
        prefix = f"""struct Pair: x,y *uint
peek(n uint,src Pair) uint: *src.x+n
put(n uint,dst Pair): *dst.y=n
run() uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 d=4 as uint
 p=Pair{{&a,&b}}
 q=Pair{{&c,&d}}
 s=&{key}
 f Fn(Pair,Pair) uint=|u,v| {{ put(n=peek(1,u),dst=v); *s }}
"""
        yield "nested_scope_" + key, prefix, " f(p,q)", key == "d"

    prefix = """struct Pair: x,y *uint
struct Row: item *Pair
run() uint:
 a=1 as uint
 b=2 as uint
 pair=Pair{&a,&b}
 row=Row{&pair}
 read Fn(uint) uint=|n| n+*row.item.x
 step Fn(*uint) uint=|dst| { *dst=9; read(0) }
"""
    for key in "ab":
        yield "invoked_field_" + key, prefix, f" step(&{key})", key == "a"

    yield from projected()


def projected():
    for name, read, hit in (
        ("cast", "*(p as const *uint)", "b"),
        ("address", "*(&*p)", "b"),
        ("choice", "*(match flag { true: p, false: r })", "bc"),
        ("slot", "**(&p)", "b"),
    ):
        prefix = f"""run(flag bool) uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 p=&a
 q=&b
 r=&c
 step Fn(*uint) uint=|dst| {{ p=q; *dst=9; {read} }}
"""
        for key in "abc":
            yield name + "_path_" + key, prefix, f" step(&{key})", key in hit

    for mode in ("closure", "interface"):
        decl = "iface Act: run(dst **uint) uint\nPair.run(dst **uint) uint { *dst=second; *first }\n" if mode == "interface" else ""
        step = "step Act=&row" if decl else "step Fn(**uint) uint=|dst| { *dst=row.second; *row.first }"
        prefix = f"""struct Pair: first,second *uint
{decl}probe() uint:
 a=1 as uint
 b=2 as uint
 c=3 as uint
 row=Pair{{&a,&b}}
 other=&c
 {step}
"""
        for key in ("row.first", "other"):
            call = "step.run" if decl else "step"
            yield mode + "_slot_" + key, prefix, f" {call}(&{key})", key == "row.first"


def main():
    compilers, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="environment_", dir=ROOT / "target") as folder:
        for label, prefix, call, overlap in cases():
            total += 1
            path = Path(folder) / (label + ".qq")
            path.write_text(prefix + call + "\n")
            results = [check(binary, path) for binary in compilers]
            local, other, _ = results[0]
            line = prefix.count("\n") + 1
            expected = Counter([("E132", line, 2)] if overlap else [])
            # Moving the captured owner also ends the environment's loan.
            if label == "owner_left":
                expected["E130", line, 2] += 1
            if not matching_results(results) or local != expected or other:
                print("FAIL", label, sorted(local.elements()), "other", other)
            else:
                passed += 1
    print(f"Call environment passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
