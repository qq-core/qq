"""Check repairs for invalidated views reused on the next loop iteration."""

import json

from test_diag_timeline import BORROW, CONFLICT, END, NAME, events, require, run


def later_iteration(binary, wd):
    source = """import std/str
scan(buf *str.Buf,n uint) uses alloc:
 s=buf.as_str()
 for i..n:
  _=s.len
  buf.push("a")
  _=s.len
"""
    path = wd / NAME
    path.write_text(source, encoding="utf-8")
    rows = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require([(r["code"], r["line"]) for r in rows] == [("E130", 7), ("E130", 5)], rows)
    for row in rows:
        require(row["timeline"] == events((BORROW, 3, 2), (END, 6, 3), (CONFLICT, row["line"], 5)), row)
    require("later iteration" not in rows[0]["help"] and "later iteration" in rows[1]["help"], rows)
    plain = run(binary, wd, NAME).stderr.decode()
    require(plain.count("later iteration") == 1 and "help: " + rows[1]["help"] in plain, plain)
    # Loop analysis can consider a back edge even for a single trip.
    path.write_text(source.replace("i..n", "i..1"))
    once = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require(any(r["line"] == 7 and "later iteration" not in r["help"] for r in once), once)
    for row in once:
        if row["line"] == 5:
            require("checker assumes a later iteration" in row["help"], row)
    # Rebuild the view for each read that follows a change, including the back edge.
    path.write_text(source.replace(" s=buf.as_str()\n", "").replace("_=s.len", "_=buf.as_str().len"))
    run(binary, wd, NAME, status=0)

    # A parameter can retain a new view. Its declaration cannot date that borrow.
    head = """import std/vec
struct Role: name str, edges vec.Vec<uint>
struct Issue: name str
struct Policy: roles vec.Vec<Role>
collect(p *Policy, out *vec.Vec<Issue>) uses alloc:
"""
    store = "out.push(Issue{p.roles[i].name})"
    change = "p.roles[i].edges.push(i)"
    loop = " for i..p.roles.len:"
    path.write_text(head + f"{loop}\n  {store}\n  {change}\n")
    row, = json.loads(run(binary, wd, NAME, "--json").stdout)["errors"]
    require(row["code"] == "E130" and row["timeline"] == events((END, 8, 3), (CONFLICT, 7, 3)), row)
    require("separate loop" in row["help"] and "store owned data" in row["help"], row)
    require("help: " + row["help"] in run(binary, wd, NAME).stderr.decode(), row)
    path.write_text(head + f"{loop} {change}\n{loop} {store}\n")
    run(binary, wd, NAME, status=0)
