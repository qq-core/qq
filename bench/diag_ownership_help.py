"""Pin the repair to its evidence and compile the corresponding edit."""

from collections import Counter
import json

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
        }
        if not flags:
            # Ordinary diagnostics identify the two written operands. The
            # graph also reports reaching definitions and deferred calls.
            expected = {line: [e for e in chain if e[0] in ("borrow_origin", "conflict_op")]
                        for line, chain in expected.items()}
        if len(report) != 10 or sites != expected or any(r.get("help") != ALIAS for r in report):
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
