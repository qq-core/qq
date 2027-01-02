"""Pin the repair to its evidence and compile the corresponding edit."""

from collections import Counter
import json

if __package__:
    from .test_diag_display_columns import run
else:
    from test_diag_display_columns import run

ALIAS_FALLBACK = "use separate storage, or finish the mutation before borrowing the value"
ALIAS = "use separate storage for the two operands, or copy the data you need before the mutable borrow"
MOVED = "use the value before moving it, or borrow it instead"
VIEW = "read the view before the move, or borrow again if you can access the new owner"
COPY = "save the data before the change or rebuild the view from a live owner. Copying the view keeps the same borrow"
CLOSED = "close this value once on each path, after its last use"
CLEANUP = "let the scheduled cleanup run. Use a smaller scope to close sooner or a new binding for a replacement"
LOOP = "borrow with '&' where a reference is accepted, or supply a fresh owner for each move"
ITERATION = "finish iterating before changing the collection, or save the changes to apply after the loop"
TRANSFER = "borrow the value here, or transfer cleanup to the new owner"
EXPECTED = {10: MOVED, 16: MOVED, 21: MOVED, 26: VIEW, 32: COPY, 33: COPY, 36: ALIAS,
            39: CLEANUP, 42: ALIAS_FALLBACK, 44: LOOP}

# Reuse the caller across assignments. A join can have more than one
# reaching definition, even for a call scheduled earlier by defer.
ALIASES = """swap(a,b *uint): *a=*b
alias() { x=4; swap(&x,&x) }
assign() { x=4; x=5; swap(&x,&x) }
maybe(flag bool):
 x=2
 if flag: x=3
 swap(&x,&x)
again(flag bool):
 x=3
 swap(&x,&x)
 x=4
 swap(&x,&x)
 defer swap(&x,&x)
 if flag: x=8
pair(x uint):
 swap(&x,&x)
 x=6
 swap(&x,&x)
exits(flag bool):
 x=1
 defer swap(&x,&x)
 if flag: return
 x=8
named():
 y=3
 swap(b=&y,a=&y)
 defer { defer swap(&y,&y) }
"""

TRANSFER_CASES = """struct Own: n uint
Own.close(): _=n
consume(v Own): v.close()
send():
 use a=Own{9}
 consume(a)
leave():
 a=Own{9}
 defer a.close()
 consume(a)
assign():
 a=Own{9}
 b=a
 _=a.n
 b.close()
bind():
 a=Own{1}
 b=Own{2}
 p=&a
 defer p.close()
 p=&b
change(s []uint):
 for v in s:
  _=v
  s[0]=4
read_closed():
 a=Own{1}
 a.close()
 _=a.n
twice():
 a=Own{2}
 a.close()
 a.close()
"""

REPAIRED = """import std/str
struct Owner: x uint
Owner.close(): _=x
Owner.view() *uint: &x
consume(v Owner): v.close()
transfer():
 a=Owner{1}
 _=a.x
 consume(a)
stale():
 a=Owner{1}
 b=a
 v=b.view()
 _=*v
 b.close()
mutate() uses alloc:
 use buf=str.buf_from("hi")
 view=buf.as_str()
 n=view.len
 buf.push("x")
 _=n
swap(a,b *uint): *a=*b
alias() { x=4; y=x; swap(&x,&y) }
mut G uint
const_pair(a,b const *uint) uses state { G=8; _=*a+*b }
global_call() uses state:
 saved=G
 const_pair(&saved,&saved)
managed() uses alloc:
 use buf=str.buf_new()
 _=buf.len
looped():
 for i in 0..3: consume(Owner{i})
read(a const *Owner): _=a.x
keep():
 use a=Owner{9}
 read(&a)
send():
 a=Owner{9}
 consume(a)
bind():
 a=Owner{1}
 b=Owner{2}
 p=&a
 defer p.close()
 q=&b
 q.close()
change(s []uint):
 for v in s: _=v
 if s.len!=0: s[0]=4
once():
 a=Owner{1}
 _=a.x
 a.close()
"""


def partial(binary, wd, name, cutover):
    from cases import build_cases

    helper = "leave the value live on every path through the helper and let the caller close it after its last use"
    view = "keep the owner live until the last use of the view, or copy the data while the view is valid"
    source = """import std/str
struct Handle: n uint
Handle.close(): _=n
struct Pair: a,b Handle
maybe(q *Handle,c bool):
 if c: q.close()
probe(c bool):
 a=Handle{1}
 maybe(&a,c)
field(p Pair,c bool):
 maybe(&p.a,c)
 p.a=Handle{2}
view(c bool) uses alloc:
 saved=""
 if c:
  local=str.buf_from("one")
  saved=local.as_str()
 _=saved.len
"""
    path = wd / name
    path.write_text(source)
    for flags in ((), (cutover,)):
        rows = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
        expected = {9: helper, 11: helper, 18: COPY if flags else view}
        if len(rows) != 3 or {r["line"]: r.get("help") for r in rows} != expected:
            raise AssertionError((binary, flags, rows))
        field = next(r for r in rows if r["line"] == 11)
        if field["timeline"][0] != dict(kind="owner_created", file=name, line=10, col=7):
            raise AssertionError((binary, field))
        if not flags and any(e["kind"] == "borrow_end" for r in rows for e in r["timeline"]):
            raise AssertionError(rows)
        plain = run(binary, wd, name, *flags).stderr.splitlines()
        if Counter(s for s in plain if s.startswith(b"help: ")) != Counter(f"help: {v}".encode() for v in expected.values()):
            raise AssertionError(plain)
    # A prior close takes precedence over the helper's conditional effect.
    path.write_text(source.split("field(p Pair")[0].replace(" maybe(&a,c)", " a.close()\n maybe(&a,c)"))
    for flags in ((), (cutover,)):
        rows = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
        if not any(r.get("help") == CLOSED for r in rows) or any(r.get("help") == helper for r in rows):
            raise AssertionError((binary, flags, rows))
    # The two checkers can choose different owners at the same call.
    path.write_text(source.split("maybe(q")[0] + """maybe(a,b *Handle,c bool):
 if c: a.close()
 if !c: b.close()
probe(c bool):
 x=Handle{1}
 y=Handle{2}
 maybe(b=&x,a=&y,c)
""")
    (row,) = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    owners = [e for e in row["timeline"] if e["kind"] == "owner_created"]
    if row.get("help") != helper or "'x'" not in row["msg"] or owners not in ([], [dict(kind="owner_created", file=name, line=9, col=2)]):
        raise AssertionError((binary, row))
    # Only a call that both reads and invalidates the view needs to be split.
    path.write_text(next(c.code for c in build_cases() if c.name == "intra_hardening_err"))
    rows = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    advice = "read the view in a separate call before the change, or copy its data into a separate owner that outlives the record"
    calls = {(r["line"], r["col"]) for r in rows if advice in r["msg"]}
    if calls != {(16, 88), (17, 88), (22, 121)} or run(binary, wd, name).stderr.count(advice.encode()) != len(calls):
        raise AssertionError((binary, rows))
    path.write_text("""import std/str
struct Row: buf str.Buf, text str, cb Fn() void
grow(r *Row) uses alloc:
 r.buf.reserve(4096)
 _=r.text.len
probe(cb Fn() void) uses alloc:
 r=Row{str.buf_from("ok"),"",cb}
 r.text=r.buf.as_str()
 grow(&r)
 grow(&r)
""")
    first, later = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    if advice not in first["msg"] or advice in later["msg"] or first["mutation"] != later["mutation"]:
        raise AssertionError((binary, first, later))
    # Declare the copy first so it still exists when the record is cleaned up.
    path.write_text("""import std/str
struct Row: buf str.Buf, text str
grow(r *Row) uses alloc:
 r.buf.reserve(4096)
 assert(r.text=="ok")
main() uses alloc:
 saved=str.buf_new()
 r=Row{str.buf_from("ok"),""}
 saved.push(r.buf.as_str())
 r.text=saved.as_str()
 grow(&r)
""")
    for flags in ((), (cutover,)):
        run(binary, wd, name, *flags, status=0)
    # A repeated mutation at the conflict still identifies the invalidation.
    path.write_text(next(c.code for c in build_cases() if c.name == "m3b_field_self_borrow"))
    (ordinary,) = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    if ordinary["code"] != "E130" or "copy the data into a separate owner that outlives the replacement" not in ordinary["msg"]:
        raise AssertionError((binary, ordinary))
    (row,) = json.loads(run(binary, wd, name, "--json", cutover).stdout)["errors"]
    if row["mutation"]["line"] != row["line"] or row.get("help") == view:
        raise AssertionError((binary, row))
    repaired = source.replace("q.close()", "_=q.n").replace('saved=""', "saved=0")
    path.write_text(repaired.replace("=local.as_str()", "=local.as_str().len").replace("_=saved.len", "_=saved"))
    for flags in ((), (cutover,)):
        run(binary, wd, name, *flags, status=0)


def closed_read(binary, wd, name):
    # Cleanup through a slot closes the replacement. The first binding
    # does not show where this value came from.
    source = """struct Leaf: n uint
Leaf.close(): _=n
iface Closer: close()
read() uint uses alloc:
 a=Leaf{1}
 a=Leaf{2}
 c Closer=&a
 p=[c]
 p[0].close()
 a.n
main() uses alloc: assert(read()==2)
"""
    (wd / name).write_text(source)
    row, = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    advice = "finish using this value before cleanup on every path, or use a fresh binding for its replacement"
    if row["code"] != "E123" or row.get("help") != advice or row["timeline"] != [
        dict(kind="conflict_op", file=name, line=10, col=2)
    ]:
        raise AssertionError((binary, row))
    plain = run(binary, wd, name).stderr
    if f"help: {advice}".encode() not in plain:
        raise AssertionError((binary, plain))
    fixed = source.replace(" p[0].close()\n a.n", " saved=a.n\n p[0].close()\n saved")
    (wd / name).write_text(fixed)
    run(binary, wd, name, status=0)


def moved_close(binary, wd, name, cutover):
    source = """import std/par
import std/str
struct Task: text str.Buf
work(t Task) uses alloc: _=t.text.as_str()
main() int uses alloc sync:
 text=str.buf_from("job")
 use group=par.scope()
 group.go(work,Task{text=text}) !thread: {
  text.close()
  return 1
 }
 return 0
"""
    advice = "remove this close. The new owner handles cleanup even on error"
    path = wd / name
    for flags in ((), (cutover,)):
        path.write_text(source)
        row, = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
        sites = [(e["kind"], e["line"], e["col"]) for e in row["timeline"]]
        if (row["code"], row.get("help"), sites) != (
            "E123", advice, [("owner_created", 6, 2), ("move_site", 8, 26), ("conflict_op", 9, 3)]
        ):
            raise AssertionError((binary, flags, row))
        if f"help: {advice}".encode() not in run(binary, wd, name, *flags).stderr.splitlines():
            raise AssertionError((binary, flags, advice))
        path.write_text(source.replace("  text.close()\n", ""))
        run(binary, wd, name, *flags, status=0)


def verify(binary, wd, name, cutover, rows, legacy):
    path = wd / name
    for flags, report in (((), legacy), ((cutover,), rows)):
        actual = {r["line"]: r.get("help") for r in report if "help" in r}
        if actual != EXPECTED or any("suggest" in r or "fix" in r for r in report):
            raise AssertionError((binary, flags, actual))
        plain = run(binary, wd, name, *flags).stderr.splitlines()
        hints = Counter(s for s in plain if s.startswith(b"help: "))
        if hints != Counter(f"help: {h}".encode() for h in EXPECTED.values()):
            raise AssertionError((binary, flags, hints))
    partial(binary, wd, name, cutover)
    paired_cleanup(binary, wd, name, cutover)
    closed_read(binary, wd, name)
    moved_close(binary, wd, name, cutover)
    path.write_text(ALIASES)
    for flags in ((), (cutover,)):
        report = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
        sites = {r["line"]: [(e["kind"], e["line"], e["col"]) for e in r["timeline"]] for r in report}
        expected = {
            2: [("owner_created", 2, 11), ("borrow_origin", 2, 21), ("conflict_op", 2, 24)],
            3: [("owner_created", 3, 17), ("borrow_origin", 3, 27), ("conflict_op", 3, 30)],
            7: [("borrow_origin", 7, 7), ("conflict_op", 7, 10)],
            10: [("owner_created", 9, 2), ("borrow_origin", 10, 7), ("conflict_op", 10, 10)],
            12: [("owner_created", 11, 2), ("borrow_origin", 12, 7), ("conflict_op", 12, 10)],
            13: [("borrow_origin", 13, 13), ("conflict_op", 13, 16), ("deferred_cleanup", 13, 2)],
            16: [("owner_created", 15, 6), ("borrow_origin", 16, 7), ("conflict_op", 16, 10)],
            18: [("owner_created", 17, 2), ("borrow_origin", 18, 7), ("conflict_op", 18, 10)],
            21: [("borrow_origin", 21, 13), ("conflict_op", 21, 16), ("deferred_cleanup", 21, 2)],
            26: [("owner_created", 25, 2), ("borrow_origin", 26, 9), ("conflict_op", 26, 14)],
            27: [("owner_created", 25, 2), ("borrow_origin", 27, 21), ("conflict_op", 27, 24), ("deferred_cleanup", 27, 10)],
        }
        if not flags:
            # Both checkers know the enclosing defer. Only the graph tracks reaching definitions.
            expected = {line: [e for e in chain if e[0] != "owner_created"] for line, chain in expected.items()}
        if len(report) != len(expected) or sites != expected or any(r.get("help") != ALIAS for r in report):
            raise AssertionError((binary, flags, report))
    path.write_text(TRANSFER_CASES)
    report = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    pending = {6: TRANSFER, 10: TRANSFER, 14: MOVED, 21: CLEANUP, 25: ITERATION, 29: CLOSED, 33: CLOSED}
    if {r["line"]: r.get("help") for r in report if "help" in r} != pending:
        raise AssertionError((binary, report))
    if any(e["kind"] == "borrow_end" for r in report if r["line"] in (29, 33) for e in r["timeline"]):
        raise AssertionError((binary, report))
    path.write_text("""import std/str
closed() uses alloc:
 b=str.buf_from("x")
 v=b.as_str()
 b.close()
 _=v.len
""")
    for flags in ((), (cutover,)):
        report = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
        if len(report) != 1 or report[0]["code"] != "E130" or report[0].get("help") != COPY:
            raise AssertionError((binary, flags, report))
    path.write_text("""exact():
 a byte[4]=[1,2,3,4]
 v bytes=a
 a[0]=7
 _=v[0]
joined(flag bool):
 a byte[4]=[1,2,3,4]
 if flag: a=[4,3,2,1]
 v bytes=a
 a[0]=7
 _=v[0]
""")
    for flags in ((), (cutover,)):
        report = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
        chains = [[(e["kind"], e["line"], e["col"]) for e in r["timeline"]] for r in report]
        if chains != [
            [("owner_created", 2, 2), ("borrow_origin", 3, 2), ("borrow_end", 4, 2), ("conflict_op", 5, 4)],
            [("borrow_origin", 9, 2), ("borrow_end", 10, 2), ("conflict_op", 11, 4)],
        ]:
            raise AssertionError((binary, flags, report))
    path.write_text(REPAIRED)
    for flags in ((), (cutover,)):
        run(binary, wd, name, *flags, status=0)


def reassigned(binary, wd):
    from test_diag_timeline import BORROW, CONFLICT, END, NAME, OWNER, events, require

    ordinary = {r["line"]: r for r in json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]}
    require(ordinary[8]["binding"] == dict(file=NAME, line=5, col=2), ordinary)
    require(ordinary[8]["timeline"] == events((OWNER, 4, 2), (BORROW, 6, 7), (END, 7, 2), (CONFLICT, 8, 4)), ordinary)
    # One arm still holds the original view. Do not claim that both took the second borrow.
    require(ordinary[14]["timeline"] == events((BORROW, 11, 2), (END, 13, 2), (CONFLICT, 14, 4)), ordinary)
    plain = run(binary, wd, NAME).stderr
    require(b"owner created at 4:2 -> borrow starts at 6:7 -> borrow ends at 7:2 -> conflict at 8:4" in plain, plain)
    require(b"owner.qq:5:2: note: view declared here" in plain, plain)


def paired_cleanup(binary, wd, name, cutover):
    from cases import build_cases
    # A write to a pinned slot has a binding in the graph. Some rejected
    # closes only occur in ordinary checking and use its active defer.
    checks = {
        "a3_h4_close_gaps_err": {17: (None, 16), 22: (None, 21)},
        "c6_defer_move_shadow_err": {10: (None, 9)},
        "defer_pointer_rebind": {7: ((5, 2), 6), 13: ((10, 2), 11), 19: ((17, 2), 18)},
        "defer_pointer_field_rebind": {16: ((14, 24), 15), 20: ((18, 24), 19)},
    }
    cases = {c.name: c.code for c in build_cases() if c.name in checks}
    for key, sites in checks.items():
        (wd / name).write_text(cases[key])
        for flags in (((), (cutover,)) if key.startswith("defer_pointer") else ((),)):
            rows = json.loads(run(binary, wd, name, "--json", *flags).stdout)["errors"]
            found = {r["line"]: r for r in rows if r["line"] in sites and r["code"] == "E123"}
            if found.keys() != sites.keys():
                raise AssertionError((binary, key, flags, found))
            for line, (binding, cleanup) in sites.items():
                row = found[line]
                events = [(e["kind"], e["line"], e["col"]) for e in row["timeline"]]
                expected = [("owner_created", *binding)] if binding else []
                col = 8 if key == "defer_pointer_field_rebind" and line == 20 else 2
                expected.extend([("conflict_op", line, col), ("deferred_cleanup", cleanup, 2)])
                if events != expected or row.get("help") != CLEANUP:
                    raise AssertionError((binary, key, flags, row))

    # A later registration can refer to the same pointer. Tuple stores can
    # share both the statement and cleanup with a different pinned slot.
    source = """struct Item: n uint
Item.close(): n=0
check():
 a=Item{1}
 b=Item{2}
 c=Item{3}
 p=&a
"""
    for body, slot, col in (
        (" defer p.close()\n defer { if false: p.close() }\n p=&c\n", "p", 2),
        (" defer { p.close()\n  b.close() }\n b,p=(Item{4},&c)\n", "b", 2),
        (" defer p.close()\n defer {\n  p=&c }\n", "p", 3),
    ):
        (wd / name).write_text(source + body)
        rows = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
        row, = (r for r in rows if r["line"] == 10 and r["msg"].startswith(f"cannot reassign '{slot}'"))
        events = [(e["kind"], e["line"], e["col"]) for e in row["timeline"]]
        if events != [("conflict_op", 10, col), ("deferred_cleanup", 8, 2)] or row.get("help") != CLEANUP:
            raise AssertionError((binary, body, row))

    # Ordinary checking can report the opposite slot from the graph at
    # a shared call site. A second close can reuse a projected pin.
    source = """struct I: n uint
I.close(): n=0
both(x,y *I) { x.close(); y.close() }
struct H: p *I
check():
 use a=I{1}
 b=I{2}
 defer b.close()
 both(y=&b,x=&a)
other():
 a=I{1}
 b=I{2}
 h=H{&a}
 defer h.p.close()
 defer { if false: h.p.close() }
 defer h.p=&b
reverse():
 a=I{1}
 b=I{2}
 h=H{&a}
 defer { if false: h.p.close() }
 defer h.p.close()
 defer h.p=&b
struct Pair: p,q I
Pair.close(): p.n=0
exit(c bool):
 h=Pair{I{1},I{2}}
 defer h.p.close()
 defer { _=c }
 defer h.close()
 if c:
  defer h.q.close()
  return
conditional(c bool):
 a=I{1}
 b=I{2}
 p=&a
 q=&b
 defer p.close()
 defer { if c: q.close() }
 q,p=(&a,&b)
record():
 a=I{1}
 b=I{2}
 h=H{&a}
 defer { if false: h.p.close() }
 defer h.p.close()
 h=H{&b}
sibling(c bool):
 h=Pair{I{1},I{2}}
 a=&h.p
 defer a.close()
 defer { if c: h.q.close() }
 h.q.close()
mixed(c bool):
 a=I{1}
 b=I{2}
 p=&a
 defer { if false: p.close() }
 defer {
  p.close()
  if c: b.close()
 }
 p=&b
"""
    (wd / name).write_text(source)
    rows = json.loads(run(binary, wd, name, "--json").stdout)["errors"]
    for line, col, slot, cleanup in (
        (9, 2, "b", 8), (16, 8, "h.p", 14), (23, 8, "h.p", 22),
        (30, 8, "h", 28), (41, 2, "q", 40), (48, 2, "h", 47),
        (54, 2, "h.q", 53), (64, 2, "p", 60),
    ):
        row, = (r for r in rows if r["line"] == line and f"'{slot}'" in r["msg"])
        expected = [("conflict_op", line, col), ("deferred_cleanup", cleanup, 2)]
        if [(e["kind"], e["line"], e["col"]) for e in row["timeline"]] != expected or row.get("help") != CLEANUP:
            raise AssertionError((binary, row))
