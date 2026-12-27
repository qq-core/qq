#!/usr/bin/env python3
"""Check SCFG move-only values and transfers through branch results."""
import argparse
import os
from pathlib import Path
import tempfile

from safety_cfg_parity import ROOT, compare, run


def cases():
    cell = "cell.Cell<uint>"
    sync = "cell.SyncCell<uint>"
    for name, ty, moved in (
        ("cell", cell, True),
        ("sync", sync, True),
        ("slot", f"mem.Uninit<{cell}>", True),
        ("owner_slot", "mem.Uninit<str.Buf>", True),
        ("optional", f"?{cell}", True),
        ("record", "Wrap", True),
        ("array", "Wrap[2]", True),
        ("plain_slot", "mem.Uninit<uint>", False),
        ("indirect", "*Wrap", False),
        ("empty", "Wrap[0]", False),
    ):
        prefix = f"""import std/cell
import std/mem
import std/str
struct Wrap: value {sync}
struct Record: item {ty}
consume(x {ty}): _=x
check(x {ty}):
"""
        yield name, prefix + " consume(x)\n consume(x)\n", moved
        if name == "cell":
            for tag, expr in (("assign", "y=x"), ("decl", f"y {ty}=x"),
                              ("field", "y=Record{x}"), ("element", "y=[x]"),
                              ("borrow", "y=&x")):
                yield tag, prefix + f" {expr}\n _=y\n consume(x)\n", tag != "borrow"

    prefix = f"""import std/cell
struct Box: value {cell}
consume(x {cell}): _=&x
maybe(ok bool,z {cell}) {cell}!bad {{ ok else bad; z }}
check(x,y,z {cell}, o,p ?{cell}, b,e bool):
"""
    for name, expr, moved in (
        ("if_arg", "consume(if b: x else: y)", True),
        ("match_decl", f"r {cell}=match b {{ true: y, false: x }}", True),
        ("nested", "r=Box{if b { match e { true: x, false: y } } else: z}", True),
        ("cast", f"r=if b: x as {cell} else: y", True),
        ("cast_outer", f"r=(if b: x else: y) as {cell}", True),
        ("catch", "r=maybe(b,z) !bad: x", True),
        ("discard", "_=o ?? x", True),
        ("bare", "o ?? x", False),
        ("replaced", "x=if b: x else: y", False),
        ("other", "r=if b: y else: z", False),
    ):
        yield name, prefix + f" {expr}\n consume(x)\n", moved
    yield "unwrap", f"""import std/cell
check(o ?{cell}) ?{cell}:
 x=o?
 o?
""", True

    for name, expr, last, moved in (
        ("owned_if", "r=if b: x else: y", "_=x", True),
        ("cast_else", "if v=(o as ?Leaf): return", "else: _=o", False),
        ("projection", "_=(match b { true:x, false:y }).n", "_=x.n", False),
        ("presence", "assert((if b: o else: p)!=none)", "assert(o!=none)", False),
    ):
        yield name, f"""struct Leaf: n uint
Leaf.close(): _=n
check(x,y Leaf, o,p ?Leaf, b bool):
 {expr}
 {last}
""", moved

    prefix = f"""import std/cell
consume(x {cell}): _=&x
again(x ?{cell}): _=&x
check(o ?{cell}):
"""
    for name, expr, moved in (
        ("binding", "if v=o: consume(v)", True),
        ("ignored", "if _=o: _=1", True),
        ("shadow", "if o=o: consume(o)", True),
        ("cast_taken", f"if v=(o as ?{cell}): consume(v)", True),
        ("early", "if v=o: return", False),
        ("guard", "v=o else return\n consume(v)", True),
        ("loop_break", "while v=o { consume(v); break }", True),
        ("loop_reset", "while v=o { o=none; consume(v) }", False),
    ):
        yield name, prefix + f" {expr}\n again(o)\n", moved
    yield "loop_repeat", prefix + " while v=o: consume(v)\n", True


def checks():
    # Reuse matrix fixtures with fresh expectations for every consuming expression.
    from cases.moves import CASES
    fixtures = {case.name: case for case in CASES}
    for name in ("global_owner_move", "global_owner_bind", "global_owner_borrow"):
        case = fixtures[name]
        lines = range(6, 6 + case.min_count) if case.expected == "err:E123" else ()
        yield name, case.code, [("E123", i, i) for i in lines]

    # Returning a named owner transfers it before defers read the original or its views.
    yield "direct_return", """import std/str
import std/vec
struct Box: b str.Buf
keep(b str.Buf) str.Buf: b
explicit(v vec.Vec<str>) vec.Vec<str>: return v
wrap(b str.Buf) ?str.Buf!bad: b
field(x Box) str.Buf uses alloc: x.b
borrow(b const *str.Buf) str: b.as_str()
""", []
    yield "direct_return_loans", """import std/str
read(b str.Buf) str.Buf uses alloc:
 defer { _=b.len }
 b
alias(b str.Buf) ?str.Buf uses alloc:
 v=b.as_str()
 defer { _=v.len }
 return b
view(b str.Buf) str uses alloc: b
struct Pair: a,b str.Buf
partial(p Pair) Pair uses alloc:
 p.a.close()
 p
repaired(p Pair) Pair uses alloc:
 p.a.close()
 p.a=str.buf_from("ok")
 p
""", [("E123", 3, 4), ("E130", 7, 8), ("E130", 9, 9), ("E123", 13, 12)]

    # The next iteration rebuilds literals. A loan from a closed named owner still expires.
    yield "loop_temporary", """struct T: n uint
T.close(): n=0
T.get() uint: n
run():
 for i..2:
  _=T{i}.get()
  _=[T{i}][0].get()
  t=T{i}
  p=&t.n
  t.close()
  _=*p
""", [("E130", 11, 10)]

    # A computed callback takes the selected owner before evaluating arguments.
    # Calling a named place through an identity cast or a pointer still borrows it.
    jobs = """check(b bool) uses alloc:
 f OwnedFn(uint) uint=move |x| { x }
 g OwnedFn(uint) uint=move |x| { x }
"""
    for name, call, moved in (
        ("if", "(if b: f else: g)", True),
        ("match", "(match b { true: f, false: g })", True),
        ("cast", "((if b: f else: g) as OwnedFn(uint) uint)", True),
        ("named", "(f as OwnedFn(uint) uint)", False),
        ("indirect", "(*(if b: &f else: &g))", False),
    ):
        yield "callback_" + name, jobs + f" _={call}(0)\n _=f(1)\n", [("E123", 5, 4)] if moved else []
    yield "callback_arg", jobs + " _=(if b: f else: g)(f(1))\n", [("E123", 4, 4)]
    for name, init, target in (
        ("array", "[%s]", "[0]"),
        ("field", "Job<OwnedFn(uint) uint>{%s}", ".f"),
    ):
        prefix = jobs if name == "array" else "struct Job<T>: f T\n" + jobs
        source = prefix + f" a={init % 'f'}\n z={init % 'g'}\n"
        line = len(source.splitlines()) + 1
        yield "callback_" + name, source + f" _=(if b: a else: z){target}(0)\n _=a{target}(1)\n", [("E123", line + 1, line)]
        yield "callback_named_" + name, source + f" _=a{target}(0)\n _=a{target}(1)\n", []

    # Two prohibited transfers must both report, without moving the fields.
    yield "field_twice", """struct Item: n uint
Item.close(): _=n
struct Box: left Item, right Item
consume(x Item): _=&x
check(b Box):
 consume(b.left); consume(b.right)
 _=b.left.n+b.right.n
""", [("E123", 6, 6)] * 2

    # A rejected take or deferred owner read has no second, synthetic view.
    yield "projected_take", """struct Leaf: n uint
Leaf.close(): n=0
struct Pair: a,b Leaf
struct Box: pad Leaf, inner Pair
replace(x Box): x.inner.b=x.inner.b
read(n uint): _=n
pending(x Pair) { defer read(x.a.n); consume(x) }
consume(x Pair): _=&x
""", [("E123", 5, 5), ("E123", 7, 7)]

    yield "carried_after_take", """struct Item: s str
Item.close(): _=s
struct Box: l,r Item
make(v str) Box: Box{Item{v},Item{v}}
check():
 a byte[3]=[1,2,3]
 x=make(a as str)
 z=x.l
 a[0]=2
 _=z.s.len
""", [("E123", 8, 8), ("E130", 10, 9)]

    # A literal may skip the read or its invalidation. A break still exits a true loop.
    yield "literal_guards", """struct Owner: n uint
Owner.close(): n=0
guarded(x Owner,b bool):
 x.close()
 _=false&&x.n==0
 _=true||x.n==0
 if false: _=x.n
 elif true: _=b
 else: _=x.n
 while false: _=x.n
 for i..2 if false: _=x.n
 _=true&&x.n==0
 _=false||x.n==0
 if b: _=x.n
 while true {b else break}
 _=x.n
 while true: continue
 _=x.n
select(p *uint) *uint:
 n=0
 true else return &n
 if true: p else: &n
live(p *uint,b bool) *uint:
 n=0
 if b: p else: &n
view(x Owner,b bool):
 p=&x.n
 if false: defer x.close()
 _=*p
 if b: defer x.close()
 _=*p
mut g=0
struct Temp: n uint
Temp.close() uses state: g+=1
cleanup(b bool) uses state:
 p=&g
 _=false&&Temp{1}.n==0
 _=if false: Temp{1}.n elif true: 0 elif Temp{1}.n==1: 1 else: Temp{1}.n
 _=*p
 _=if b: Temp{1}.n else: 1
 _=*p
""", [("E123", line, 4) for line in (12, 13, 14, 16)] + [("E122", 23, 23), ("E130", 31, 30), ("E130", 41, 40)]

    # A known result can skip the next operand without skipping a move or cleanup on the way.
    yield "compound_guards", """struct Owner: n uint
Owner.close(): n=0
consume(x Owner) bool: x.n!=0
guarded(x Owner,b bool):
 x.close()
 if !true||b&&false: _=x.n
 elif !(!b&&false): _=b
 else: _=x.n
 _=(b||true)||x.n==0
 _=(b&&false)&&x.n==0
 _=!b&&x.n==0
 _=b||false||x.n==0
 while !(b||true): _=x.n
 for i..2 if b&&!true: _=x.n
 while b||true {b else break}
 _=x.n
 b&&false else return
 _=x.n
left(x Owner):
 if consume(x)&&false: _=x.n
 _=x.n
right(x Owner,b bool):
 _=b&&consume(x)||true
 _=x.n
mut g=0
struct Temp: n uint
Temp.close() uses state: g+=1
cleanup(b bool) uses state:
 p=&g
 _=(b||!false)||Temp{1}.n==0
 _=if b&&!true: Temp{1}.n else: 0
 _=*p
 _=Temp{1}.n==0&&false
 _=*p
loop_test() uses state:
 p=&g
 while b=Temp{1}.n==0&&false: break
 _=*p
guard_test() uses state:
 p=&g
 Temp{1}.n==0||true else return
 _=*p
arm_test() uses state:
 p=&g
 if Temp{1}.n==0||true: _=*p
right_read() uses state:
 p=&g
 _=(Temp{1}.n==0&&false)||*p==0
scalar_read() uses state:
 p=&g
 _=Temp{1}.n&&*p==0
""", [("E123", line, 5) for line in (11, 12, 16)] + [
        ("E123", 21, 20), ("E123", 24, 23), ("E130", 34, 33),
        ("E130", 38, 37), ("E130", 42, 41), ("E130", 45, 45), ("E130", 48, 48), ("E130", 51, 51),
    ]

    yield "optional_cast", """struct Leaf: n uint
Leaf.close(): _=n
struct Box: item ?Leaf
mut G ?Leaf
check(b Box) uses state:
 if v=((G as ?Leaf) as ?Leaf): _=v.n
 if v=(b.item as ?Leaf): _=v.n
""", [("E123", 6, 6), ("E123", 7, 7)]

    for name, source, moved in cases():
        lines = source.splitlines()
        first_use = next(i + 2 for i, line in enumerate(lines) if line.startswith("check("))
        yield name, source, [("E123", len(lines), first_use)] if moved else []

    # A returned address can identify a mutation without proving an automatic drop.
    owner = """struct Leaf: n uint
Leaf.close(): n=0
get(p *Leaf) *Leaf: p
check() uint:
 use x=Leaf{1}
 v=&x.n
"""
    yield "returned_owner", owner + " *get(&x)=Leaf{2}\n *v\n", [("E123", 7, 7), ("E130", 8, 7)]
    yield "trusted_store", owner.replace("use x=", "x=") + " trust { *get(&x)=Leaf{4} }\n *v\n", [("E130", 8, 7)]
    yield "other_owner", owner + " use y=Leaf{2}\n *get(&y)=Leaf{3}\n *v\n", [("E123", 8, 8)]
    yield "direct_owner", owner.replace("use x=", "x=") + " x=Leaf{2}\n x.n\n", []
    yield "plain_record", owner.replace("Leaf.close(): n=0\n", "").replace("use x=", "x=") + " *get(&x)=Leaf{2}\n x.n\n", []

    yield "binding_scope", """import std/str
check(o ?str.Buf) byte uses alloc:
 s="x"
 if v=o: s=v.as_str()
 s[0]
""", [("E130", 5, 4)]
    yield "loop_rebind", """struct Leaf: n uint
Leaf.close(): _=n
consume(x Leaf): _=&x
check(o ?Leaf):
 while v=o { o=none; consume(v) }
 _=o
""", []

    # Re-entering a binding overwrites its old value. The source is still read.
    prefix = """struct Cursor: src const []uint
Cursor.next() ?const []uint: src
Cursor.view() const []uint: src
enum Entry: Slice(const []uint), Empty
struct Holder: value ?const []uint
check(a,b const []uint):
"""
    for name, body in (
        ("while", "while c.next() as v: break"),
        ("if", "if v=c.next(): _=v.len"),
        ("match", "match Entry.Slice(c.view()) { Slice(v): _=v.len, Empty: return }"),
        ("declaration", "v const []uint=c.view()\n  _=v.len"),
    ):
        yield "fresh_" + name, prefix + " for i..2:\n  c=Cursor{a}\n  " + body + "\n", []

    for name, body in (
        ("shadow", "v=c.next()\n c.src=b\n if v=v: _=v.len"),
        ("field", "h=Holder{c.next()}\n c.src=b\n if v=h.value: _=v.len"),
        ("index", "h=[c.next()]\n c.src=b\n if v=h[0]: _=v.len"),
        ("loop", "while c.next() as v:\n  c.src=b\n  _=v.len"),
    ):
        yield "stale_" + name, prefix + " c=Cursor{a}\n " + body + "\n", [("E130", 10, 9)]


def check_cell_reads(binaries, folder):
    from test_scfg_cutover_gate import cases as gate_cases

    source = next(text for name, _, text in gate_cases() if name == "cell_view")
    path = folder / "cell_view.qq"
    path.write_text(source)
    reports = [run(binary, path.relative_to(ROOT), False)[0] for binary in binaries]
    compare(*reports)
    # A read in a short-circuit successor carries the same cause as the rejected get.
    reads = [(d["primary"]["line"], d["primary"]["col"], d["origin"]["line"], d["invalidation"]["line"])
             for d in reports[0]["findings"] if d["code"] == "E130"]
    assert reads == [(7, 6, 5, 6)], reads


def check_owner_messages(binaries, folder):
    from cases import Case
    from safety_cfg_cutover import invoke
    # The second capture shares the first capture's span. A closed field does
    # not establish that the whole owner was closed.
    source = """struct Value: n uint
Value.close(): n=0
struct Pair: left,right Value
apply(f Fn() uint) uint: f()
take(source Value):
 copy=source
 _=source.n
twice():
 owned=Value{1}
 owned.close()
 owned.close()
captured(x,y Value) uint:
 z=y
 apply(|| x.n+y.n)
Value.check():
 self.close()
 _=self.n
field(x Pair):
 x.left.close()
 _=x.left.n
"""
    expected = [
        (7, 4, "use of moved owning value 'source'"),
        (11, 2, "double-close of already-closed 'owned'"),
        (14, 8, "closure captures moved owning value 'y'"),
        (17, 4, "use of closed/freed variable 'self'"),
        (20, 4, "use of closed/freed value"),
    ]
    (folder / "main.qq").write_text(source)
    case = Case("owner_messages", "temporal", "check", "err:E123", source)
    for binary in binaries:
        report, _ = run(binary, "main.qq", False, cwd=folder)
        rows, _, rc = invoke(binary, case, "main.qq", folder, ROOT, (), 120, require_solver_work=True)
        shadow = [(d["primary"]["line"], d["primary"]["col"], d["msg"])
                  for d in report["findings"] if d["code"] == "E123"]
        direct = [(d["line"], d["col"], d["msg"]) for d in rows if d["code"] == "E123"]
        assert rc == 1 and shadow == direct == expected, (binary, shadow, direct)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_move_", dir=ROOT / "target") as folder:
        check_owner_messages(binaries, Path(folder))
        check_cell_reads(binaries, Path(folder))
        total, failures = 2, 0
        for name, source, expected in checks():
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            reports = [run(binary, path.relative_to(ROOT), not expected)[0] for binary in binaries]
            compare(*reports)
            report = reports[0]
            assert report["fns_solved"] and not report["fns_widened"], (name, report)
            actual = [(d["code"], d["primary"]["line"], d["invalidation"]["line"])
                      for d in report["findings"]]
            if actual != expected:
                print("FAIL", name, actual, expected)
                failures += 1
            total += 1
    print(f"Move-only values passed {total - failures}/{total} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
