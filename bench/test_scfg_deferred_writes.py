#!/usr/bin/env python3
"""Check deferred writes at scope exit and the storage they affect."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_cutover_gate import check
else:
    from scfg_test_args import parse_compilers
    from test_scfg_cutover_gate import check


def writes():
    code = """import std/vec
struct State: items Vec<uint>,n uint
State.later() uint uses alloc:
 defer { BODY }
 n
see(x *uint,n uint): *x+=n
run(p *State) uses alloc:
 see(&p.items[0],p.later())
"""
    for name, body, sites in [("write", "items.push(1)", [(8, 2)]), ("read", "_=items.len", [])]:
        source = code.replace("BODY", body)
        yield name, source, sites
        method = source.replace("run(p *State)", "State.run()").replace("p.", "")
        yield "implicit_" + name, method, sites
    # A deferred write reads the pointer at exit, after any later deferred assignment.
    for name, last, old, new in (
        ("rebound", "p=y", False, True),
        ("prior_guard", "p=y", False, True),
        ("early", "if x.n==0: return 0\n p=y", True, True),
        ("guard", "x.n!=0 else return 0\n p=y", True, True),
        ("conditional", "x.n!=0 else return 0\n defer { p=y }", True, True),
        ("reverse", "defer { p=y }", False, True),
    ):
        source = f"""import std/vec
struct State: items Vec<uint>,n uint
later(x,y *State) uint uses alloc:
 p=x
 defer {{ p.items.push(1) }}
 {last}
 1
see(v *uint,n uint): *v+=n
first(x,y *State) uses alloc:
 see(&x.items[0],later(x,y))
second(x,y *State) uses alloc:
 see(&y.items[0],later(x,y))
"""
        if name == "prior_guard":
            source = source.replace(" p=x", " p=x\n x.n!=0 else return 0")
        line = source.count("\n")
        yield "defer_" + name, source, ([(line - 2, 2)] if old else []) + ([(line, 2)] if new else [])


def deferred_effects():
    # The by-value cleanup expires the vector view, leaving the borrowed row source live.
    # Direct reads of a closed owner stop before the saved-view check.
    yield "deferred_owner", """import std/vec
struct Row: name str
struct Table: first Row,rows Vec<Row>
Table.close() uses alloc: rows.close()
struct Context: tab *Table
make(s *Context) Table uses alloc:
 v=Table{}
 v.first=s.tab.rows[0]
 v.rows.push(s.tab.rows[0])
 v
finish(t Table) uses alloc: defer t.close()
good(s *Context) uint uses alloc:
 t=make(s)
 finish(t)
 s.tab.rows.len
moved(s *Context) uint uses alloc:
 t=make(s)
 v=t.rows.as_slice()
 finish(t)
 v[0].name.len
finish_ptr(p *Table) uses alloc: defer p.close()
pointer(t *Table) uint uses alloc:
 finish_ptr(t)
 t.rows.len
struct Ref: other *Table
Ref.close() uses alloc: other.close()
finish_ref(r Ref) uses alloc: defer r.close()
delegate(t *Table) uint uses alloc:
 r=Ref{other=t}
 finish_ref(r)
 t.rows.len
""", [("E130", 20, 2), ("E123", 24, 2), ("E123", 31, 2)]
    # Delegating the close can write through a const pointer in a nested field.
    delegated = """import std/vec
struct Table: rows Vec<uint>
Table.close() uses alloc: rows.close()
struct Link: target const *Table
struct Batch: link Link,items Vec<uint>
retire(t const *Table) uses alloc:
 trust {
  p=t as *Table
  p.close()
 }
Batch.close() uses alloc:
 retire(link.target)
 items.close()
finish(b Batch) uses alloc: defer b.close()
direct(t *Table) uint uses alloc:
 finish(Batch{link=Link{target=t}})
 t.rows.len
saved(t *Table) uint uses alloc:
 v=t.rows.as_slice()
 finish(Batch{link=Link{target=t}})
 v.len
"""
    yield "deferred_delegate", delegated, [("E123", 17, 2), ("E130", 21, 2)]
    # Trivial drop of a vector element says nothing about explicit use by the method.
    elements = delegated.replace("link Link,items Vec<uint>", "items Vec<Link>")
    elements = elements.replace("retire(link.target)", "retire(items[0].target)")
    elements = elements.replace("finish(Batch{link=Link{target=t}})",
                                "b=Batch{}\n b.items.push(Link{target=t})\n finish(b)")
    yield "deferred_element", elements, [("E123", 19, 2), ("E130", 25, 2)]
    # A fallible assignment can run cleanup with either pointer.
    yield "deferred_try", """import std/vec
struct State: items Vec<uint>,n uint
maybe(y *State) *State!bad:
 y.n!=0 else bad
 y
later(x,y *State) uint!bad uses alloc:
 p=x
 defer { p.items.push(1) }
 p=maybe(y)?
 1
see(v *uint,n uint): *v+=n
first(x,y *State) uses alloc:
 see(&x.items[0],later(x,y) !bad: 0)
second(x,y *State) uses alloc:
 see(&y.items[0],later(x,y) !bad: 0)
""", [(code, line, 2) for code in ("E130", "E132") for line in (13, 15)]


def guard_exits():
    # The exit operand can change a binding seen by earlier defers only.
    push = "defer { p.items.push(1) }"
    value = "if x.n==0 { p=y; 0 } else { 1 }"
    guard = f"x.n!=0 else return ({value})"
    for name, body, targets in (
        ("return", [push, guard], "xy"),
        ("outer", [push, f"if x.n<2 {{ {guard} }}"], "xy"),
        ("fail", [push, f"x.n!=0 else fail bad({value})"], "xy"),
        ("later", [guard, push], "x"),
        ("continuation", [guard, "p.items.push(1)"], "x"),
        ("reverse", [push, "defer { p=z }", guard], "z"),
        ("between", [push, "x.n!=3 else return 0", "defer { p=z }", guard], "xz"),
    ):
        result = "uint!bad(uint)" if name == "fail" else "uint"
        call = "later(x,y,z)" + (" !bad(n): n" if name == "fail" else "")
        lines = ["import std/vec", "struct State: items Vec<uint>,n uint",
                 f"later(x,y,z *State) {result} uses alloc:", " p=x",
                 *(" " + op for op in body), " 1", "see(v *uint,n uint): *v+=n"]
        sites = []
        for arg in "xyz":
            lines += [f"view_{arg}(x,y,z *State) uint uses alloc:", f" v={arg}.items.as_slice()",
                      f" _={call}", " v[0]", f"loan_{arg}(x,y,z *State) uses alloc:",
                      f" see(&{arg}.items[0],{call})"]
            if arg in targets:
                sites.extend([("E130", len(lines) - 2, 2), ("E132", len(lines), 2)])
                # The handler joins with the earlier borrow still live.
                if name == "fail":
                    sites.append(("E130", len(lines), 2))
        yield "guard_" + name, "\n".join(lines) + "\n", sites


def cases():
    for name, source, sites in writes():
        yield name, source, [("E132", line, col) for line, col in sites]
    yield from deferred_effects()
    yield from guard_exits()


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_deferred_writes_") as folder:
        for total, (name, source, sites) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            observed = [check(binary, path) for binary in binaries]
            if any(r[0] != Counter(sites) or r[1] or r[2] != observed[0][2] for r in observed):
                print(f"FAIL {name} expected {sites}, got {[r[:2] for r in observed]}")
                continue
            passed += 1
    print(f"Deferred writes passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
