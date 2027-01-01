#!/usr/bin/env python3
"""Compare operand evaluation with reads from detached scalar values."""
import argparse
import json
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .cases import build_cases
    from .test_scfg_cutover_gate import ROOT, check
else:
    from cases import build_cases
    from test_scfg_cutover_gate import ROOT, check


def receiver_fields():
    code = """import std/vec
struct State: items Vec<uint>,n uint
State.later() uint uses alloc:
 n++
 n
see(x *uint,n uint): *x+=n
run(p *State) uses alloc:
"""
    for name, extra, action, borrow, conflict in (
        ("sibling", "", "n++", "&p.items[0]", False),
        ("same", "", "n++", "&p.n", True),
        ("grow", "", "items.push(1)", "&p.items[0]", True),
        ("both", "", "n++; items.push(1)", "&p.items[0]", True),
        ("mixed", "", "n++; defer { items.push(1) }", "&p.items[0]", True),
        ("pointer", ",other *uint", "n++", "&p.items[0]", True),
        ("slice", ",xs []uint", "n++", "&p.items[0]", True),
        ("trusted", "", "trust { n++ }", "&p.items[0]", True),
    ):
        head = code.replace("n uint\nState.later", f"n uint{extra}\nState.later").replace("n++", action)
        call = f" see({borrow},p.later())\n"
        yield "field_" + name, head + call, [(8, 2)] if conflict else []
        method = head.replace("run(p *State)", "State.run()")
        yield "implicit_" + name, method + call.replace("p.", ""), [(8, 2)] if conflict else []
    yield "saved_sibling", code + " q=&p.items[0]\n see(q,p.later())\n", []

    rows = """struct Item: tag str, n uint
struct Table: rows Item[2],pos uint
Table.mark(i uint) uint { pos++; i }
Table.find(i uint,n str) bool:
 row=&rows[self.mark(i)]
 row.tag==n
"""
    for name, before, after, conflict in (
        ("eager", "", "", False),
        ("mixed", "pos++", "pos++; defer { rows[i].n++ }", True),
        ("member", "pos++", "rows[i].n++", True),
        ("text", "pos++", 'rows[i].tag="c"', True),
        ("parent", "pos++", "rows=[Item{},Item{}]", True),
        ("byte", "pos uint", "pos byte", True),
        ("word", "pos uint", "pos word", True),
        ("pointer", "n uint", "n *uint", True),
        ("slice", "n uint", "n []uint", True),
        ("trust", "pos++", "trust { pos++ }", True),
    ):
        yield "rows_" + name, rows.replace(before, after), [(5, 7)] if conflict else []


def cases():
    yield from receiver_fields()
    head = """set(x *uint) uint { *x=3; 1 }
see(x *uint,n uint) uint: *x+n
both(n uint) (uint,uint): (n,n)
ident(n uint) uint: n
run(x,y uint,xs uint[4],ok bool) uint:
"""
    # Each writer can target the borrowed value or an independent parameter.
    for name, body in (
        ("sum", "set(&{})" + "+1" * 64),
        ("branch", "if ok { " * 20 + "set(&{})" + " } else: 0" * 20),
        ("index", "if ok { xs[set(&{})]++; 0 } else: 0"),
        ("unpack", "if ok { a,b=both(set(&{})); a+b } else: 0"),
        ("guard", "if ok { set(&{})>0 else return 2; 0 } else: 0"),
        ("invariant", "if ok { for i..3 inv set(&{})>0 { _=i; break }; 0 } else: 0"),
        ("callee", "[ident,ident][set(&{})](1)"),
    ):
        for arg in ("x", "y"):
            expr = body.replace("{}", arg)
            yield f"nested_{name}_{arg}", head + f" see(&x,{expr})\n", [(6, 2)] if arg == "x" else []

    for arg in ("x", "y"):
        code = f"""set(p *uint) uint {{ *p=3; 1 }}
see(p *uint,n uint) uint: *p+n
run(x,y uint,ok bool) uint!bad(uint):
 see(&x,if ok {{ fail bad(set(&{arg})) }} else: 1)
"""
        yield "payload_" + arg, code, [(4, 2)] if arg == "x" else []

    # The precise write to slot zero cannot hide a second write through the slice.
    for array in ("xs", "zs"):
        code = f"""set(p *uint) uint {{ *p=3; 1 }}
full(s []uint) uint {{ s[1]=4; 2 }}
add(a,b uint) uint: a+b
run(xs,zs uint[4]) uint:
 ys={array}[..]
 add(xs[1],set(&xs[0])+full(ys))+ys[2]
"""
        yield "backing_" + array, code, [(6, 2)] if array == "xs" else []

    matrix = {c.name: c.code for c in build_cases()}
    projected = matrix["e132_projected_index_nested_write"]
    yield "projected", projected, [(5, 36), (6, 34), (9, 2)]
    yield "implicit", matrix["w126_implicit_receiver_both"], [(5, 23)]
    yield "nested_calls", matrix["nc_alias_call_err"], [(8, 15), (9, 35), (10, 35), (11, 44), (12, 55)]
    for name in ("e132_projected_index_disjoint_and_detached", "w126_implicit_receiver_independent", "nc_alias_call_ok"):
        yield name, matrix[name], []
    yield "copied_scalar", """struct Output: code uint,first,second uint
read(n uint) uint uses alloc:
 trust { if n!=0: free(n as *byte) }
 0
run(out uint[5]) Output uses alloc:
 Output{out[4],read(out[0]),read(out[2])}
""", []
    yield "callback_address", """import std/vec
import std/str
add(a,b uint) uint: a+b
run(xs *vec.Vec<str.Buf>,key Fn(const *str.Buf) uint) uint:
 add(key(&xs[0] as const *str.Buf),key(&xs[1] as const *str.Buf))
check(xs *vec.Vec<str.Buf>) uint:
 other=""
 n=run(xs,|a| { other=a.as_str(); 129-a.len })
 n
""", []
    prefix = projected.split("direct(")[0]
    head = prefix + """struct Pair: a,b uint
run(h *Holder,b bool) uses alloc:
 xs=h.first
"""
    for name, expr, col in (
        ("argument", "add(a=h.first[0]+1,b=write(h.first))", 2),
        ("address_index", "add(*(&xs[h.first[0]]),write(h.first))", 2),
        ("dereference", "add(*(&xs[0]),write(xs))", 2),
        ("copied_source", "add(xs[0],write(h.first))", 2),
        ("branch", "add(if b: h.first[0] else: 0,write(h.first))", 2),
        ("record", "_=Pair{h.first[0],write(h.first)}", 4),
        ("array", "_=[write(h.first),h.first[0]]", 4),
        ("sibling", "add(xs[0],write(h.second))", 0),
        ("same_operand", "add(h.first[0]+write(h.first),0)", 0),
        ("two_writes", "add(write(h.first),write(h.first))", 0),
    ):
        yield name, head + f" {expr}\n", [(8, col)] if col else []
    slots = prefix + """bump(p *uint) uint { *p+=1; *p }
get(p const *uint) uint: *p
run(xs *vec.Vec<uint>,i uint) uint uses alloc:
"""
    for name, expr, bad in (
        ("same_slot", "add(bump(&xs[0]),xs[0])", True),
        ("same_slot_reversed", "add(xs[0],bump(&xs[0]))", True),
        ("siblings", "add(bump(&xs[0]),xs[1])", False),
        ("siblings_reversed", "add(xs[1],bump(&xs[0]))", False),
        ("dynamic", "add(bump(&xs[0]),xs[i])", True),
        ("two_slots", "add(bump(&xs[0]),bump(&xs[1]))", False),
        ("two_mutations", "add(bump(&xs[1]),bump(&xs[1]))", True),
        ("callee_read", "add(get(&xs[0]),write(xs))", True),
        ("callee_write", "add(bump(&xs[0]),write(xs))", True),
    ):
        yield name, slots + f" {expr}\n", [(8, 2)] if bad else []
    fields = """struct Box: xs uint[2]
bump(p *uint) uint { *p+=1; *p }
add(a,b uint) uint: a+b
"""
    for name, signature, base in (
        ("explicit", "Box.run()", "self.xs"),
        ("unqualified", "Box.run()", "xs"),
        ("parameter", "run(b *Box)", "b.xs"),
    ):
        for i in (0, 1):
            source = fields + f"{signature} uint:\n add(bump(&{base}[0]),{base}[{i}])\n"
            yield f"{name}_{i}", source, [(5, 2)] if i == 0 else []


def expected_trace(name, signature):
    # Selfhost additionally locates the deferred mutation inside the nested operand.
    sites = {"field_mixed": (8, 6, 18), "implicit_mixed": (8, 6, 16), "rows_mixed": (5, 7, 12)}
    if name not in sites:
        return signature
    line, start, end = sites[name]
    raw, = signature.elements()
    row = json.loads(raw)
    binding = dict(file=row["file"], line=line, col=start)
    mutation = dict(binding, col=end)
    row.update(binding=binding, mutation=mutation)
    if name != "rows_mixed":
        # Only the paired trace identifies which two operands need separate storage.
        if row.get("help") != "use separate storage, or finish the mutation before borrowing the value":
            raise AssertionError((name, row))
        row["help"] = "use separate storage for the two operands, or copy the data you need before the mutable borrow"
        row["timeline"] = [dict(binding, kind="borrow_origin"), dict(mutation, kind="conflict_op")]
        if name == "field_mixed":
            row["timeline"].insert(0, dict(binding, line=7, col=5, kind="owner_created"))
    return Counter([json.dumps(row, sort_keys=True)])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    passed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_operands_", dir=ROOT / "target") as folder:
        for total, (name, source, sites) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source)
            first, second = (check(binary, path) for binary in binaries)
            wanted = Counter(("E132", line, col) for line, col in sites)
            if (first[1] or first[0] != wanted or first[:2] != second[:2]
                    or second[2] != expected_trace(name, first[2])):
                print("FAIL", name, first[:2], second[:2], "expected", wanted)
                continue
            passed += 1
    print(f"Nested operands passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
