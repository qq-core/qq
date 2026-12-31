#!/usr/bin/env python3
"""Check the active defer reported for a rejected manual close."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from test_diag_timeline import BORROW, CLEANUP, CONFLICT, NAME, OWNER, ROOT, events, run

HEADER = """struct Hold: n uint
Hold.close() uses io: print_u(n)
struct Pair: item Hold
struct Duo: left,right Hold
Duo.close() uses io { left.close(); right.close() }
probe(flag bool) uses io:
"""

REFS = """struct Refs: p,q *Hold
Refs.close() uses io { p.close(); q.close() }
"""

CASES = (
    (
        "two pending closes of one field",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.left.close()\n x.left.close()\n",
        (10, 2), None, "x.left",
    ),
    (
        "only the older field close is still pending",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.left.close()\n",
        (9, 8), (8, 2), "x.left",
    ),
    (
        "an earlier sibling pointer pins the binding without closing it",
        " a=Hold{1}; b=Hold{2}\n x=Refs{&a,&b}\n defer x.p.close()\n defer x.q.close()\n x.q.close()\n",
        (11, 2), (10, 2), "x.q",
    ),
    (
        "a later sibling pointer is independent",
        " a=Hold{1}; b=Hold{2}\n x=Refs{&a,&b}\n defer x.q.close()\n defer x.p.close()\n x.q.close()\n",
        (11, 2), (9, 2), "x.q",
    ),
    (
        "a whole close after a pin still overlaps",
        " a=Hold{1}; b=Hold{2}\n x=Refs{&a,&b}\n defer x.p.close()\n defer x.close()\n defer x.q.close()\n x.q.close()\n",
        (12, 2), None, "x.q",
    ),
    (
        "a whole value and its field are closed by one defer",
        " x=Duo{Hold{1},Hold{2}}\n defer { x.close(); x.left.close() }\n x.left.close()\n",
        (9, 2), (8, 2), "x.left",
    ),
    (
        "a separate whole cleanup precedes the field cleanup",
        " x=Duo{Hold{1},Hold{2}}\n defer x.close()\n defer x.left.close()\n x.left.close()\n",
        (10, 2), None, "x.left",
    ),
    (
        "a separate whole cleanup follows the field cleanup",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.close()\n x.left.close()\n",
        (10, 2), None, "x.left",
    ),
    (
        "whole local through an alias",
        " x=Hold{1}\n defer x.close()\n p=&x\n p.close()\n",
        (10, 2), (8, 2), "x",
    ),
    (
        "projected place through an alias in a nested defer",
        " x=Pair{Hold{1}}\n p=&x.item\n defer x.item.close()\n defer { defer p.close() }\n",
        (10, 16), (9, 2), "x.item",
    ),
    (
        "possible owner replacement before scheduling",
        " x=Hold{1}\n if flag: x=Hold{2}\n defer x.close()\n x.close()\n",
        (10, 2), (9, 2), "x",
    ),
    (
        "several fields share a registration in a detached frame",
        " x=Duo{Hold{1},Hold{2}}\n defer { x.left.close(); x.right.close() }\n defer { defer x.close() }\n",
        (9, 16), (8, 2), "x",
    ),
    (
        "early return retires an inner registration",
        " x=Hold{1}\n"
        " defer:\n"
        "  x=Hold{2}\n"
        "  p *Hold=&x\n"
        "  defer p.close()\n"
        "  defer p.close()\n"
        " if flag:\n"
        "  defer x.close()\n"
        "  return\n",
        (12, 9), (11, 3), "x",
    ),
    (
        "two registrations overlap the manual close",
        " x=Duo{Hold{1},Hold{2}}\n defer x.left.close()\n defer x.right.close()\n x.close()\n",
        (10, 2), None, "x",
    ),
)


def require(ok, *details):
    if not ok:
        raise AssertionError(details)


def prior_close(binary, wd):
    # The read can follow the close on an earlier iteration. The first owner is gone.
    (wd / NAME).write_text("""import std/str
probe(flag bool) uses alloc:
 data=str.buf_from("first")
 data.close()
 data=str.buf_from("next")
 for i..2:
  _=data.len
  if flag: data.close()
""", encoding="utf-8")
    rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    read, = [row for row in rows if row["line"] == 7]
    again, = [row for row in rows if row["line"] == 8]
    require(read["code"] == "E123" and read.get("mutation") == dict(file=NAME, line=8, col=12), binary, rows)
    require(again["code"] == "E123" and "mutation" not in again, binary, rows)
    human = run(binary, wd, NAME).stderr.decode()
    require(human.count(f"{NAME}:8:12: note:") == 1 and f"{NAME}:4:2: note:" not in human, binary, human)


def result_closed(binary, wd):
    header = """import std/vec
struct Item: name str, size uint
"""
    base = header + """probe(s str) Item uses alloc:
 list=vec.new<Item>()
 list.push(Item{s, 1})
"""
    tail = " return list[0]\n"
    branch = header + """probe(s str, flag bool) uint uses alloc:
 item=if flag {
  list=vec.new<Item>()
  list.push(Item{s, 1})
  list[0]
 } else: Item{s, 0}
 return item.size
"""
    msg = "this result may depend on 'list' after scope cleanup"
    help_text = "build the result from input that outlives this scope, or copy the data into a longer-lived owner"
    for source, binding, conflict, cleanup in (
        (base + tail, (4, 2), (6, 9), None),
        (base + " defer list.close()\n" + tail, (4, 2), (7, 9), (6, 2)),
        (base + " use p=&list\n _=p\n" + tail, (4, 2), (8, 9), (6, 2)),
        (branch, (5, 3), (7, 3), None),
    ):
        (wd / NAME).write_text(source, encoding="utf-8")
        row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
        require((row["code"], row["msg"], row.get("help")) == ("E123", msg, help_text), binary, row)
        trace = [(CONFLICT, *conflict)]
        if cleanup:
            trace.append((CLEANUP, *cleanup))
        require(row["timeline"] == events(*trace), binary, row)
        at = row["origin"]
        require((at["file"], at["line"], at["col"], at["reason"]) == (NAME, *binding, "binding declared here"), binary, row)
        human = run(binary, wd, NAME).stderr.decode()
        require(msg in human and "help: " + help_text in human and "binding declared here" in human, binary, human)
    (wd / NAME).write_text(base + " return Item{s, list[0].size}\n", encoding="utf-8")
    run(binary, wd, NAME, status=0)


def container_cleanup(binary, wd):
    source = """import std/vec
struct Sock: n uint
Sock.close(): n=0
struct Client: sock Sock
retire(p *Sock): p.close()
probe(flag bool) uses alloc panic:
 clients=vec.new<Client>()
 clients.push(Client{Sock{1}})
"""
    loop = " for j..clients.len: clients[j].sock.close()\n"
    replace = " clients=vec.new<Client>()\n"
    both = source.replace("retire(p *Sock): p.close()", "Sock.both(p *Sock) { self.close(); p.close() }")
    manual = "leave cleanup to the container, or remove the whole element outside iteration and let it close at scope exit"
    indirect = "remove the close here and let the owner handle cleanup"
    for text, help_text, sites in (
        # The graph reports the other operand of the same call.
        (both + " use w=Sock{2}\n clients[0].sock.both(&w)\n", manual, [(CONFLICT, 10, 2)]),
        (source + replace + loop, manual, [(OWNER, 9, 2), (CONFLICT, 10, 22)]),
        (source + " if flag:" + replace + loop, manual, [(CONFLICT, 10, 22)]),
        (source.replace(" clients=vec", " use clients=vec") + " retire(&clients[0].sock)\n",
         manual, [(OWNER, 7, 2), (BORROW, 9, 9), (CONFLICT, 9, 2), (CLEANUP, 7, 2)]),
        (source + " s=&clients[0].sock\n s.close()\n", indirect, [(CONFLICT, 10, 2)]),
    ):
        (wd / NAME).write_text(text, encoding="utf-8")
        raw = run(binary, wd, NAME, "--json").stdout
        row, = json.loads(raw)["errors"]
        require(raw.count(b'"help":') == 1, binary, raw)
        require(row["code"] == "E123" and row.get("help") == help_text, binary, row)
        require(row["timeline"] == events(*sites) and not {"suggest", "fix"}.intersection(row), binary, row)
        human = run(binary, wd, NAME).stderr.decode()
        require([s for s in human.splitlines() if s.startswith("help:")] == ["help: " + help_text], binary, human)
    # The nested receiver and outer cleanup start in the same column.
    chain = source.replace("retire(p *Sock): p.close()", """struct Done: ok bool
Sock.finish() Done { self.close(); Done{true} }
Done.also(p *Sock) { _=ok; p.close() }""")
    (wd / NAME).write_text(chain + " use w=Sock{2}\n clients[0].sock.finish().also(&w)\n", encoding="utf-8")
    rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    element, = [r for r in rows if r.get("help") == manual]
    require(element["timeline"] == events((CONFLICT, 12, 2)), binary, rows)
    repair = source + " if flag:\n  gone=clients.swap_remove(0)\n  _=gone.sock.n\n"
    (wd / NAME).write_text(repair, encoding="utf-8")
    run(binary, wd, NAME, status=0)


def check(binary, wd):
    result_closed(binary, wd)
    container_cleanup(binary, wd)
    prior_close(binary, wd)
    for label, source, conflict, cleanup, place in CASES:
        (wd / NAME).write_text(HEADER + source + REFS + "main() uses io: probe(true)\n", encoding="utf-8")
        result = run(binary, wd, NAME, "--json")
        require(result.returncode == 1, binary, label, result)
        rows = json.loads(result.stdout)["errors"]
        msg = f"cannot manually close '{place}' (already scheduled in 'defer')"
        row, = [row for row in rows if row["msg"] == msg and (row["line"], row["col"]) == conflict]
        require((row["code"], row["file"], row["line"], row["col"]) == ("E123", NAME, *conflict), binary, label, row)
        trace = [(CONFLICT, *conflict)]
        if cleanup:
            trace.append((CLEANUP, *cleanup))
        require(row["timeline"] == events(*trace), binary, label, row)
        require(not {"origin", "binding", "mutation", "fix", "suggest"}.intersection(row), binary, label, row)
        result = run(binary, wd, NAME)
        require(result.returncode == 1, binary, label, result)
        human = result.stderr.decode()
        header = f"{NAME}:{conflict[0]}:{conflict[1]}: error[E123]: {msg}"
        section = human.split(header, 1)[1].split("error[", 1)[0]
        if cleanup:
            display = f"  timeline: conflict at {conflict[0]}:{conflict[1]} -> deferred cleanup at {cleanup[0]}:{cleanup[1]}"
            require(display in section.splitlines(), binary, label, section)
        else:
            require("  timeline: " not in section, binary, label, section)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-deferred-close-") as folder:
        check(args.qq.resolve(), Path(folder))
    print("PASS scheduled manual close timelines")
