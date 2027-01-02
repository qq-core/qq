#!/usr/bin/env python3
"""Check cleanup locations in Stage 0 and Selfhost."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HANDLE = """struct Handle: n uint
Handle.close(): _=n
"""
PAIR = HANDLE + "struct Pair: a,b Handle\n"
FIELDS = "leave the fields live so the owner can close them together"
IMPLICIT = "cannot implicitly close '{}' with a closed field"


def partial(line, col, owner, site=None):
    origin = None
    if site:
        origin = (*site[:2], f"This call closes '{owner}.{site[2]}'. Leave it live for cleanup of '{owner}'.")
    return (line, col, "E123", IMPLICIT.format(owner), origin)


CASES = (
    # An unrelated invalidated view selects the scalar shortcut in both compilers.
    ("scalar-owner", """struct Item: n uint
struct Record { item Item; rows [1]Item }
Record.close(): _=item
probe(h,g Record) uses alloc mem:
 b=str.buf_with_cap(8)
 view=b.as_str()
 b.push("x")
 k=h
 g.close()
 _=(h.item).n
 _=(g.rows[0]).n
 k.close()
 b.close()
""", ((10, 5, "E123", "use of moved owning value 'h'", None),
      (11, 5, "E123", "use of closed/freed variable 'g'", None))),
    ("closed-receiver", PAIR + """Handle.get() uint: n
probe(p *Pair) uint:
 p.a.close()
 p.a.get()
""", ((7, 2, "E123", "use of closed field 'p.a'", None),)),
    ("closed-index-base", """import std/vec
probe(flag bool) uint uses alloc:
 items=vec.new<uint>()
 items.push(1)
 if flag: items.close()
 items[0]
""", ((6, 2, "E123", "use of closed/freed variable 'items'", None),)),
    ("closed-index-receiver", HANDLE + """Handle.get() uint: n
struct Group: a [2]Handle
probe(p *Group) uint:
 p.a[1].close()
 p.a[1].get()
""", ((7, 2, "E123", "use of closed element 'p.a[1]'", None),)),
    ("closed-function-field", """struct Callback: get fn() uint
Callback.close(): _=get
struct Target: a Callback
probe(p *Target) uint:
 p.a.close()
 p.a.get()
""", ((6, 2, "E123", "use of closed field 'p.a.get'", None),)),
    ("stdlib-field", """import std/str
struct Pair: a,b str.Buf
probe(p Pair) uses alloc:
 p.a.close()
 _=p.b.len
""", (partial(3, 1, "p", (4, 2, "a")),)),
    ("conditional-close", PAIR + """probe(p Pair,c bool):
 if c: p.a.close()
 _=p.b.n
""", (partial(4, 1, "p"),)),
    ("different-branch-sites", PAIR + """probe(p Pair,c bool):
 if c: p.a.close() else: p.a.close()
 _=p.b.n
""", (partial(4, 1, "p"),)),
    ("same-site-on-both-edges", PAIR + """probe(p Pair,c bool):
 p.a.close()
 if c: _=p.b.n
 _=p.b.n
""", (partial(4, 1, "p", (5, 2, "a")),)),
    ("independent-owners", PAIR + """probe(p Pair):
 q=Pair{Handle{1},Handle{2}}
 p.a.close()
 q.b.close()
""", (partial(4, 1, "p", (6, 2, "a")), partial(5, 2, "q", (7, 2, "b")))),
    ("two-fields", PAIR + """probe(p Pair):
 p.a.close()
 p.b.close()
""", (partial(4, 1, "p"),)),
    ("nested", HANDLE + """struct Inner: item Handle
struct Outer: inner Inner
probe(p Outer):
 p.inner.item.close()
""", (partial(5, 1, "p"),)),
    ("indexed", HANDLE + """struct Bag: items [2]Handle
probe(p Bag):
 p.items[0].close()
""", (partial(4, 1, "p"),)),
    ("function-scope", PAIR + """left(p Pair):
 p.a.close()
 _=p.b.n
right(p Pair):
 p.b.close()
 _=p.a.n
""", (partial(4, 1, "p", (5, 2, "a")), partial(7, 1, "p", (8, 2, "b")))),
    ("helper-call", PAIR + """done(handle *Handle): handle.close()
probe(p Pair):
 done(&p.a)
""", (partial(5, 1, "p", (6, 2, "a")),)),
    ("conditional-helper-reinit", PAIR + """maybe(q *Handle,c bool):
 if c: q.close()
probe(p Pair,c bool):
 maybe(&p.a,c)
 p.a=Handle{2}
 p.a.close()
""", (partial(6, 1, "p", (9, 2, "a")),
      (7, 2, "E123", "helper may leave an owning field only conditionally closed", None))),
    ("reinit-close", PAIR + """probe(p Pair):
 p.a.close()
 p.a=Handle{2}
 p.a.close()
""", (partial(4, 1, "p", (7, 2, "a")),)),
    ("branch-reinit-close", PAIR + """probe(p Pair,c bool):
 if c: p.a.close() else: p.a.close()
 p.a=Handle{2}
 p.a.close()
""", (partial(4, 1, "p", (7, 2, "a")),)),
    ("reset-before-sibling", PAIR + """probe(p Pair,c bool):
 p.a.close()
 if c: p.a=Handle{2} else: p.a=Handle{3}
 p.b.close()
""", (partial(4, 1, "p", (7, 2, "b")),)),
    ("reset-or-untouched", PAIR + """probe(c bool):
 p=Pair{Handle{0},Handle{1}}
 if c:
  p.a.close()
  p.a=Handle{2}
 p.b.close()
""", (partial(5, 2, "p", (9, 2, "b")),)),
    ("conditional-sibling-reset", PAIR + """probe(p Pair,c bool):
 p.a.close()
 p.b.close()
 if c: p.a=Handle{2}
""", (partial(4, 1, "p"),)),
    ("reinit-clears-only-one-path", PAIR + """probe(p Pair):
 p.a.close()
 p.b.close()
 p.a=Handle{2}
""", (partial(4, 1, "p", (6, 2, "b")),)),
    ("separate-exits", PAIR + """probe(p Pair,c bool):
 if c:
  p.a.close()
  return
 p.b.close()
""", (partial(4, 1, "p", (6, 3, "a")),)),
    ("whole-owner-replacement", PAIR + """probe(p Pair):
 p.a.close()
 p=Pair{Handle{3} Handle{4}}
""", (partial(4, 1, "p", (5, 2, "a")),)),
    ("uninitialized-owner", PAIR + """probe():
 p Pair
 p.a=Handle{1}
 p.b=Handle{2}
 p.a.close()
""", (partial(5, 2, "p", (8, 2, "a")),)),
    ("cast-temporary-close", HANDLE + """struct Boxed: h Handle
wrap(h Handle) Boxed: Boxed{h}
probe(a,b,c Handle) uses mem:
 (Boxed{a} as Handle).close()
 drop_val(&(wrap(b) as Handle))
 drop_val(&(wrap(c) as Boxed))
 _=c.n
""", ((6, 2, "E123", "cannot close a temporary owner (bind it first)", None),
      (7, 2, "E123", "cannot close a temporary owner (bind it first)", None),
      (9, 4, "E123", "use of moved owning value 'c'", None))),
    ("packed-owning-field", HANDLE + """packed struct Pair: a,b Handle
probe(p Pair) uses mem:
 p.a.close()
""", (partial(4, 1, "p", (5, 2, "a")),
      (5, 2, "E116", "cannot call method on unaligned packed struct field", None))),
    *((f"{layout}pointer-field", HANDLE + f"""{layout}struct Boxed: a *Handle
Boxed.close(): a.close()
probe(h *Handle):
 b=Boxed{{h}}
 b.a.close()
""", (partial(6, 2, "b", (7, 2, "a")),)) for layout in ("", "packed ")),
)

# Leaving the field live repairs the cleanup in every layout.
LEAVE_ALIVE = ("stdlib-field", "uninitialized-owner", "packed-owning-field", "pointer-field", "packed pointer-field")
REPAIRS = tuple((f"leave-{name}-live", source.replace("\n p.a.close()\n", "\n _=0\n")
                 .replace("\n b.a.close()\n", "\n _=0\n"), ())
                for name, source, _ in CASES if name in LEAVE_ALIVE)
REPAIRS += (("reinitialize-owned-field", PAIR + """probe(p Pair):
 p.a.close()
 p.a=Handle{2}
""", ()),)

RETURN_OWNER = """import std/str
struct Wrap: name str.Buf
make(bad bool) Wrap !bad uses alloc:
 use b=str.buf_from("ok")
 if bad: fail bad
 Wrap{name=b}
"""
MANAGED_HANDLE = HANDLE + "sink(h Handle): _=h.n\n"
DEFER_OWNER = MANAGED_HANDLE + """probe():
 h=Handle{1}
 defer h.close()
 sink(h)
"""
DOUBLE_MANAGED = DEFER_OWNER.replace(" h=Handle", " use h=Handle")
RETURN_REPLAY = MANAGED_HANDLE + """probe(b bool):
 use h=Handle{1}
 defer sink(h)
 if b: return
"""
NESTED_REPLAY = MANAGED_HANDLE + """probe():
 use h=Handle{1}
 defer:
  use k=Handle{2}
  defer sink(h)
  defer sink(k)
"""
USE_MOVE = "cannot move '{}' from a 'use' binding (bind without 'use' to transfer ownership)"
DEFER_MOVE = "cannot move 'h' while a 'defer' needs it (borrow it or let the new owner handle cleanup)"
BOTH_MOVE = "cannot move 'h' with both 'use' and 'defer' scheduled (remove both to transfer ownership)"
CLEANUP = "cleanup scheduled here"
MANAGED_MOVES = (
    ("return-from-use", RETURN_OWNER,
     ((6, 12, "E123", USE_MOVE.format("b"), (4, 2, CLEANUP)),)),
    ("pass-with-defer", DEFER_OWNER,
     ((7, 7, "E123", DEFER_MOVE, (6, 2, CLEANUP)),
      (6, 8, "E123", "use of moved owning value 'h'", None))),
    ("pass-with-both-cleanups", DOUBLE_MANAGED,
     ((7, 7, "E123", BOTH_MOVE, (6, 2, CLEANUP)),
      (6, 8, "E123", "use of moved owning value 'h'", None))),
    ("use-pending-at-return", RETURN_REPLAY,
     ((6, 13, "E123", USE_MOVE.format("h"), (5, 2, CLEANUP)),)),
    ("use-pending-in-nested-defer", NESTED_REPLAY,
     ((9, 14, "E123", USE_MOVE.format("k"), (7, 3, CLEANUP)),
      (8, 14, "E123", USE_MOVE.format("h"), (5, 2, CLEANUP)))),
    ("defer-pending-in-same-scope", DEFER_OWNER.replace(" sink(h)", " defer sink(h)"),
     ((7, 13, "E123", DEFER_MOVE, (6, 2, CLEANUP)),
      (6, 8, "E123", "use of moved owning value 'h'", None))),
)
MANAGED_REPAIRS = (
    ("return-without-use", RETURN_OWNER.replace(" use b=", " b="), ()),
    ("borrow-with-defer", DEFER_OWNER.replace("sink(h Handle)", "sink(h const *Handle)").replace(" sink(h)", " sink(&h)"), ()),
    ("remove-both-cleanups", DOUBLE_MANAGED.replace(" use h=", " h=").replace(" defer h.close()\n", ""), ()),
)


CUTOVER_CASES = tuple(
    case for case in CASES + REPAIRS if case[0] in (
        "stdlib-field", "conditional-close", "different-branch-sites", "same-site-on-both-edges",
        "independent-owners", "two-fields", "nested", "leave-stdlib-field-live",
    )
)
CUTOVER_CASES += (
    ("local-close", PAIR + """probe():
 p=Pair{Handle{1},Handle{2}}
 p.a.close()
""", (partial(5, 2, "p", (6, 2, "a")),)),
    ("aliased-close", PAIR + """probe(p Pair):
 h=&p.a
 h.close()
""", (partial(4, 1, "p"),)),
    ("separate-branch-sites", PAIR + """probe(p Pair,c bool):
 q=Pair{Handle{1},Handle{2}}
 if c: q.b.close() else: q.b.close()
 p.a.close()
""", (partial(4, 1, "p", (7, 2, "a")), partial(5, 2, "q"))),
    ("helper-closes-sibling", PAIR + """close_b(p *Pair): p.b.close()
probe(p Pair):
 close_b(&p)
 p.a.close()
""", (partial(5, 1, "p"),)),
    ("method-closes-sibling", PAIR + """Pair.close_b(): b.close()
probe(p Pair):
 p.close_b()
 p.a.close()
""", (partial(5, 1, "p"),)),
    ("dead-helper-close", PAIR + """close_b(p *Pair): p.b.close()
probe(p Pair):
 for i..0: close_b(&p)
 p.a.close()
""", (partial(5, 1, "p", (7, 2, "a")),)),
    ("managed-sibling-close", PAIR + """probe(p Pair):
 if true:
  use q=&p.b
 p.a.close()
""", (partial(4, 1, "p"),)),
    ("dead-managed-close", PAIR + """probe(p Pair):
 for i..0:
  use q=&p.b
 p.a.close()
""", (partial(4, 1, "p", (7, 2, "a")),)),
    ("wrapped-sibling-close", PAIR + """struct Ref: target *Handle
struct Guard: link Ref
Guard.close(): link.target.close()
struct Holder: b Guard
probe(p Pair):
 h=Holder{Guard{Ref{&p.b}}}
 p.a.close()
 h.b.close()
""", (partial(9, 2, "h", (11, 2, "b")), partial(8, 1, "p"))),
    ("pointer-receiver", PAIR + """probe(p Pair,q *Pair):
 p.a.close()
 q.b.close()
""", (partial(4, 1, "p"),)),
    ("dead-pointer-close", PAIR + """probe(p Pair,q *Pair):
 p.a.close()
 for i..0: q.b.close()
""", (partial(4, 1, "p", (5, 2, "a")),)),
    ("restored-sibling-write", PAIR + """probe(p Pair,n uint):
 p.a.close()
 for i..n:
  p.b.close()
  p.b=Handle{i}
  p.b.n=i
""", (partial(4, 1, "p", (5, 2, "a")),)),
    ("increment-sibling", PAIR + """probe(p Pair):
 p.a.close()
 p.b.n++
""", (partial(4, 1, "p", (5, 2, "a")),)),
    ("dead-sibling-close", PAIR + """ping(): _=0
probe(p Pair):
 ping()
 p.a.close()
 for i..0: p.b.close()
""", (partial(5, 1, "p", (7, 2, "a")),)),
    ("alias-restores-before-return", PAIR + """probe(p Pair,c bool):
 p.a.close()
 if c:
  q=&p
  q.a=Handle{2}
  return
""", (partial(4, 1, "p"), (8, 3, "E123", "cannot drop the old value automatically "
                           "(mutate in place or assign directly to the owner)", None))),
    ("earlier-return", PAIR + """probe(p Pair,c bool):
 if c: return
 p.a.close()
""", (partial(4, 1, "p"),)),
)


# The first and last fields have the same bit in different groups. Check both loop exits.
WIDE = HANDLE + "struct Group: " + ",".join(f"slot{i}" for i in range(65)) + """ Handle
probe(p Group,n uint):
 p.slot64.close()
 for i..n:
  p.slot63.close()
  p.slot0.close()
  p.slot63=Handle{i}
"""
RESETS = tuple(
    case for case in CASES if case[0] in (
        "reinit-close", "branch-reinit-close", "reinit-clears-only-one-path",
        "reset-before-sibling", "conditional-sibling-reset", "reset-or-untouched",
    )
) + (
    ("range-restored", WIDE + "  p.slot0=Handle{i}\n  if i==1: return\n", (partial(4, 1, "p", (5, 2, "slot64")),)),
    ("range-early-return", WIDE + "  if i==1: return\n  p.slot0=Handle{i}\n",
     (partial(4, 1, "p"), partial(10, 12, "p"))),
)


def check(compiler, folder, name, source, expected, *, plain=False, cutover=False):
    path = folder / "main.qq"
    path.write_text(source, encoding="utf-8")

    def run(*flags):
        mode = ("--safety-cfg-cutover",) if cutover else ()
        return subprocess.run(
            [str(compiler), "check", "--no-cache", *mode, *flags, str(path)], text=True, capture_output=True,
            timeout=30, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        )

    proc = run("--json")
    if proc.returncode != int(bool(expected)):
        raise AssertionError((compiler, name, proc.stdout, proc.stderr))
    result = json.loads(proc.stdout)
    if cutover:
        report = result["safety_cfg_cutover"]
        if not report["frontend_ok"] or not report["complete"] or report["legacy_safety_runs"] != 0:
            raise AssertionError((compiler, name, report))
    rows = []
    for item in result.get("errors", []):
        if Path(item["file"]).resolve() != path:
            raise AssertionError((compiler, name, item))
        origin = item.get("origin")
        if origin:
            if Path(origin["file"]).resolve() != path or origin.get("chain"):
                raise AssertionError((compiler, name, item))
            origin = (origin["line"], origin["col"], origin["reason"])
        if item["msg"].startswith("cannot implicitly close '") and item["msg"].endswith("with a closed field"):
            if item.get("help") != (None if origin else FIELDS):
                raise AssertionError((compiler, name, item))
        elif item.get("help") == FIELDS:
            raise AssertionError((compiler, name, item))
        rows.append((item["line"], item["col"], item["code"], item["msg"], origin))
    # The cutover solver tracks possible closes. Only the ordinary checker
    # proves which field remains closed on every cleanup path.
    wanted = [(*row[:4], None) if cutover else row for row in expected]
    if Counter(rows) != Counter(wanted):
        raise AssertionError((compiler, name, rows, wanted))
    if cutover:
        for line, col, code, msg, site in expected:
            if not site:
                continue
            at = dict(file=str(path), line=site[0], col=site[1])
            conflict = dict(kind="conflict_op", **at)
            if not any((d["line"], d["col"], d["code"], d["msg"]) == (line, col, code, msg)
                       and d.get("mutation") == at and conflict in d.get("timeline", [])
                       for d in result["errors"]):
                raise AssertionError((compiler, name, at, result["errors"]))
    lines = []
    if plain:
        proc = run()
        output = proc.stdout + proc.stderr
        if proc.returncode != 1:
            raise AssertionError((compiler, name, output))
        count = sum(item.get("help") == FIELDS for item in result["errors"])
        if output.count("help: " + FIELDS) != count:
            raise AssertionError((compiler, name, output))
        for line, col, code, msg, origin in expected:
            if f":{line}:{col}: error[{code}]: {msg}" not in output:
                raise AssertionError((compiler, name, output))
            if origin:
                reason = "related ownership operation here" if cutover else origin[2]
                prefix = f":{origin[0]}:{origin[1]}: note: "
                if prefix + reason not in output or output.count(prefix) != 1:
                    raise AssertionError((compiler, name, output))
        # Stage 0 also prints source excerpts.
        lines = [s for s in output.splitlines() if s.startswith((f"{path}:", "  timeline:", "help:"))]
        if not lines:
            raise AssertionError((compiler, name, output))
    return result.get("errors", []), result.get("warnings", []), lines


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    options = parser.parse_args()
    with tempfile.TemporaryDirectory() as temp:
        folder = Path(temp).resolve()
        ordinary = CASES + MANAGED_MOVES + REPAIRS + MANAGED_REPAIRS
        for cutover, group in ((False, ordinary), (True, CUTOVER_CASES + RESETS)):
            for case in group:
                plain = bool(case[2])
                stage0 = check(options.qqc.resolve(), folder, *case, cutover=cutover, plain=plain)
                selfhost = check(options.qq.resolve(), folder, *case, cutover=cutover, plain=plain)
                if stage0 != selfhost:
                    raise AssertionError((case[0], stage0, selfhost))
    cases = len(CASES + MANAGED_MOVES)
    repairs = len(REPAIRS + MANAGED_REPAIRS)
    print(f"PASS {cases} E123 cleanup cases and {repairs} repairs in both compilers "
          f"plus {len(CUTOVER_CASES + RESETS)} paired cutover cases")
