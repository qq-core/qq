#!/usr/bin/env python3
"""Check the borrow relationships visible inside a closure body."""
import argparse
from pathlib import Path
import tempfile

from cases import Case, build_cases
from safety_cfg_cutover import invoke
from safety_cfg_parity import ROOT, compare, run


HEADER = """struct Owner: n uint
Owner.view() *uint: &n
Owner.mutate(): n+=1
Owner.close(): n=0
call_it(cb Fn()): cb()
run(flag bool) uint:
 o=Owner{7}
 q=Owner{8}
 r=Owner{9}
 s=o.view()
"""


def cases():
    owner = """struct Path: n uint
Path.close(): _=n
struct Entry: path Path
Entry.close(): path.close()
f(visit Fn(Entry) bool,n uint) bool:
"""
    for name, body in (("move_temp", " visit(Entry{Path{n}})"), ("move_named", " e=Entry{Path{n}}\n visit(e)")):
        yield Case(name, "temporal", "check", "pass", owner + body + "\n"), []
    for name, setup, body in (
        ("direct", "", "o.mutate(); *@s"),
        ("reversed", "", "x=*s; o.mutate(); x"),
        ("joined", "p=&q; if flag { p=&o }", "p.mutate(); *@s"),
        ("disjoint", "p=&q; if flag { p=&r }", "p.mutate(); *s"),
        ("rebound", "p=&o; p=&q", "p.mutate(); *s"),
        ("copy", "p=&o; t=p", "t.mutate(); *@s"),
        ("indirect", "p=&o; pp=&p", "(*pp).mutate(); *@s"),
        ("nested", "", "d=|| { o.mutate(); *@s }; d()"),
        ("callback", "p=&o", "call_it(|| { p.mutate() }); *@s"),
        ("writer", "d=|| { o.mutate() }", "d(); *@s"),
        ("copy_writer", "d=|| { o.mutate() }; e=d", "e(); *@s"),
        ("forward_writer", "d=|| { o.mutate() }", "call_it(d); *@s"),
        ("nested_writer", "d=|| { o.mutate() }", "e=|| { d(); *@s }; e()"),
        ("chained_writer", "d=|| { o.mutate() }; e=|| { d() }", "e(); *@s"),
        ("other_writer", "d=|| { q.mutate() }", "d(); *s"),
        ("reader_before_writer", "d=|| { o.mutate() }", "x=*s; d(); x"),
        ("uncalled_writer", "d=|| { o.mutate() }", "_=d; *s"),
        ("captured_reader", "d=|| *s", "o.mutate(); @d()"),
        ("reader_first", "d=|| *s", "x=d(); o.mutate(); x"),
        ("only_one_arm", "", "if flag { o.mutate() }; *@s"),
        ("early_exit", "", "if flag { o.mutate(); return 0 }; *s"),
    ):
        text = HEADER + (f" {setup}\n" if setup else "") + " c=|| { " + body + " }\n c()\n"
        site = [(i, line.index("@") + 1) for i, line in enumerate(text.splitlines(), 1) if "@" in line]
        yield Case(name, "temporal", "check", "err:E130" if site else "pass", text.replace("@", "")), site
    # Returned closures retain their sites across branch results and forwarding.
    for name, sites, text in (
        ("return_local_capture", [(3, 2)], """f() Fn() uint:
 x=1
 || x
"""),
        ("return_nested_scalar", [(2, 10), (2, 15)], """f(x uint) uint:
 cb=|| { || { || x } }
 _=cb
 0
"""),
        ("return_inline_if", [(1, 49), (1, 60)], """f(x, y uint, choose bool) Fn() uint: if choose: || x else: || y
"""),
        ("return_match", [(1, 61), (1, 76)], """f(x, y uint, choose bool) Fn() uint: match choose { true => || x, false => || y }
"""),
        ("return_catch", [(5, 25)], """get(cb Fn() uint, choose bool) Fn() uint !oops:
 if choose: fail oops
 cb
f(x uint, cb Fn() uint, choose bool) Fn() uint:
 get(cb,choose) !oops { || x }
"""),
        ("return_trust", [(1, 30)], """f(x uint) Fn() uint: trust { || x }
"""),
        ("return_forwarded_local", [(4, 2)], """forward(cb Fn() uint) Fn() uint: cb
f(x uint) Fn() uint:
 cb=|| x
 forward(cb)
"""),
        ("return_if_forwarded", [], """f(cb Fn() uint, choose bool) Fn() uint: if choose: cb else: || 7
"""),
        ("return_rebound", [], """f(x uint) Fn() uint:
 cb=|| x
 cb=|| 7
 cb
"""),
    ):
        yield Case(name, "temporal", "check", "err:E122" if sites else "pass", text), sites
    # Whole-record moves must preserve the same loans in either field order.
    for fields in ("k uint, s *uint", "s *uint, k uint"):
        for owner in ("o", "q"):
            for nested in (True, False):
                start = HEADER.split("call_it(")[0] + f"""struct Sink: {fields}
Sink.close(): k=0
run() uint:
 o=Owner{{7}}
 q=Owner{{8}}
 v=o.view()
 h=Sink{{s=v}}
"""
                body = f"{owner}.mutate(); *h.s"
                text = start + (" c=|| { " + body + " }\n c()\n" if nested else " " + body + "\n")
                name = f"layout_{fields[0]}_{owner}_{'inner' if nested else 'outer'}"
                site = [(12, 22 if nested else 15)] if owner == "o" else []
                yield Case(name, "temporal", "check", "err:E130" if site else "pass", text), site
    selected = {
        "arena_closure_reset_reuse_e130": (5, 45),
        "closure_buf_view_grow_e130": (5, 60),
        "closure_pair_buf_view_e130": (6, 54),
        "closure_pair_arena_view_e130": (6, 23),
        "closure_ptr_pair_buf_view_e130": (7, 54),
        "closure_cap_owner_and_ptr_e130": (6, 61),
        "closure_captures_closure_e130": (7, 52),
        "w143_clos_wide_capture_arena_e130_err": (69, 426),
    }
    for case in build_cases():
        if case.name in selected:
            yield case, [selected.pop(case.name)]
    if selected:
        raise AssertionError(selected)


def record_reads():
    prefix = """import std/vec
mut count=0
struct Row: name str,rank uint,other vec.Vec<str>
Row.close() uses alloc: other.close()
visit(cb Fn(const *Row) uint) uint uses alloc:
 bytes byte[1]=[65]
 use row=Row{bytes as str,7,vec.new<str>()}
 cb(&row)
width(s str,n uint=1) uint: s.len+n
"""
    # The callback parameter can have the same spelling as the hidden environment.
    reader = "read() uint uses alloc: visit(|__env| __env.name.len)\n"
    # Every matching body must qualify, in either declaration order.
    for name, head, expr, accepted, ordinary in (
        ("explicit", "", "width(r.name,r.rank)", True, True),
        ("return", "", "{ return r.name.len }", True, True),
        ("return_default", "", "{ return width(r.name) }", False, True),
        ("default", "", "width(r.name)", False, True),
        ("child", "", "r.other[0].len", False, True),
        ("capture", "n uint", "r.rank+n", False, True),
        ("store", "out *str", "{ *out=r.name; r.rank }", False, False),
    ):
        other = f"peer({head}) uint uses alloc: visit(|r| {expr})\n"
        for order, tail in (("first", reader + other), ("last", other + reader)):
            case = Case(f"record_{name}_{order}", "temporal", "check", "pass" if accepted else "err:E122", prefix + tail)
            yield case, [] if accepted else [(8, 2)], ordinary


def forwarded_records():
    header = """import std/str
mut count=0
struct Row: name str,rank uint
visit(cb Fn(const *Row,const *Row) int) int:
 bytes byte[1]=[65]
 a=Row{bytes as str,1}
 b=Row{"x",2}
 cb(&a,&b)
"""
    body = """order(a,b Row) int:
 c=str.cmp(a.name,b.name)
 if c!=0: return c
 if a.rank!=b.rank: return if a.rank>b.rank: 1 else: -1
 0
read() int: visit(|a,b| order(*a,*b))
"""
    ptr = body.replace("a,b Row", "a,b const *Row").replace("order(*a,*b)", "order(a,b)")
    peer = "opaque(a,b const *Row,n int=0) int: n\npeer() int: visit(|a,b| opaque(a,b))\n"
    # Instantiating a vector of the same type populates the cleanup cache.
    # It must not change the result for the unrelated call in visit.
    vector = "extra() uses alloc:\n use rows=vec.new<Row>()\n _=rows.len\n"
    for name, text, accepted in (
        ("value", header + body, True),
        ("pointer", header + ptr, True),
        ("vector", "import std/vec\n" + header + body + vector, True),
        ("close", header + "Row.close(): rank=0\n" + ptr, False),
        ("default", header + peer, False),
        ("peer", header + ptr + peer, False),
        ("nested_defer", header + ptr.replace(": 1 else:", " { defer { _=a.rank }; 1 } else:"), False),
        ("temporary", header + 'struct View: name str\nView.close(): name=""\n' + ptr.replace("a.name", "View{a.name}.name"), False),
    ):
        site = [] if accepted else [(text.splitlines().index(" cb(&a,&b)") + 1, 2)]
        yield Case(f"forwarded_{name}", "temporal", "check", "pass" if accepted else "err:E122", text), site, True


def table_reads():
    header = """import std/vec
import std/str
mut count=0
struct Entry: title str
struct Table: items vec.Vec<Entry>
struct Row: name str,rank uint
visit(cb Fn(const *Row,const *Row) int) int:
 bytes byte[1]=[65]
 a=Row{bytes as str,0}
 b=Row{"x",1}
 cb(&a,&b)
"""
    helper = """order(t const *Table,a,b Row) int:
 if a.rank!=b.rank: return str.cmp(t.items[a.rank].title,t.items[b.rank].title)
 str.cmp(a.name,b.name)
"""
    read = "read(t const *Table) int: visit(|a,b| order(t,*a,*b))\n"
    literal = """read(t const *Table) int:
 visit(|a,b| { c=str.cmp(a.name,b.name); if c!=0: c else: str.cmp(t.items[a.rank].title,t.items[b.rank].title) })
"""
    save = "save(dst *str) int: visit(|a,b| { *dst=a.name; 0 })\n"
    # Each matching callback must leave the input local, in either declaration order.
    for name, text, accepted, ordinary in (
        ("inline", literal, True, True),
        ("value", helper + read, True, True),
        ("pointer", helper.replace("a,b Row", "a,b const *Row") + read.replace("*a,*b", "a,b"), True, True),
        ("mutable", literal.replace("const *Table", "*Table"), False, True),
        ("default", helper.replace("a,b Row", "a,b Row,n uint=0") + read, False, True),
        ("address", literal.replace("a.rank", "(&a.name[0]) as uint"), False, True),
        ("write_first", save + helper + read, False, False),
        ("write_last", literal + save, False, False),
    ):
        site = [] if accepted else [(11, 2)]
        case = Case(f"table_{name}", "temporal", "check", "pass" if accepted else "err:E122", header + text)
        yield case, site, ordinary


def text_pointers():
    # With a global in scope every matching comparator must leave the input local.
    header = """import std/vec
import std/str
mut count=0
"""
    values = """ use v=vec.new<str>()
 v.push("b")
 v.push("a")
"""
    read = header + "order() uses alloc:\n" + values + " v.sort_by(|a,b|str.cmp(*a,*b))\n"
    save = "keep(out *str) uses alloc:\n" + values + " v.sort_by(|a,b| { *out=*a; str.cmp(*a,*b) })\n"
    yield Case("text_pointer_sort", "temporal", "check", "pass", read), [], True
    yield Case("text_pointer_writer", "temporal", "check", "err:E122", read + save), [(8, 2), (13, 2)], False
    returned = """mut count=0
visit(cb Fn(const *str) str) str:
 bytes byte[1]=[65]
 text=bytes as str
 cb(&text)
read() str: visit(|p| *p)
"""
    yield Case("text_pointer_return", "temporal", "check", "err:E122", returned), [(2, 1)], False


def check(binaries, folder, case, expected, ordinary_pass):
    (folder / "main.qq").write_text(case.code)
    reports, direct = [], []
    code = case.expected.removeprefix("err:")
    for compiler in binaries:
        report, _ = run(compiler, "main.qq", ordinary_pass, cwd=folder)
        reports.append(report)
        rows, marker, _ = invoke(compiler, case, "main.qq", folder, ROOT, (), 120, require_solver_work=True)
        if not marker["frontend_ok"] or not marker["complete"]:
            raise AssertionError((case.name, marker))
        local = [r for r in rows if r["file"] == "main.qq"]
        sites = [(code, line, col) for line, col in expected]
        if [(r["code"], r["line"], r["col"]) for r in local] != sites:
            raise AssertionError((case.name, compiler, local, sites))
        shadow = [(r["code"], r["primary"]["line"], r["primary"]["col"]) for r in report["findings"]]
        if shadow != sites:
            raise AssertionError((case.name, compiler, shadow, sites))
        if code == "E130":
            for row in local:
                if row["binding"]["line"] >= row["line"] or row["mutation"]["line"] != row["line"]:
                    raise AssertionError(row)
        direct.append((local, marker))
    compare(*reports)
    if direct[0] != direct[1]:
        raise AssertionError((case.name, direct))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("-k", "--filter", default="")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("use different compilers")
    # Ordinary safety does not see through a separately captured writer.
    inputs = ((case, site, not site or case.name.endswith("writer")) for case, site in cases())
    rows = (*inputs, *record_reads(), *forwarded_records(), *table_reads(), *text_pointers())
    selected = [row for row in rows if args.filter in row[0].name]
    if not selected:
        parser.error("no matching cases")
    with tempfile.TemporaryDirectory(prefix="closure_inputs_") as folder:
        for case, site, ordinary_pass in selected:
            check(binaries, Path(folder), case, site, ordinary_pass)
    print(f"Closure input loans passed for {len(selected)} paired cases")


if __name__ == "__main__":
    main()
