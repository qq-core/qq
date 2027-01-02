"""Check reads of closed indexed fields and their open siblings."""
import argparse
import os
from tempfile import TemporaryDirectory

from cases import Case, projected_cleanup
from cases.implicit import _check, _run
from safety_matrix import DEFAULT_SELFHOST, STD_DIR, run_case


CASES = [
    *projected_cleanup.CASES,
    _run("indexed_pointer_temporary", """struct Pair: p,q *Leaf
struct Table: rows Pair[2]
ROW=257 as byte
pick(t *Table) *Leaf uses panic:
 p=t.rows[ROW].p
 return p
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  c=Leaf{3}
  d=Leaf{4}
  t=Table{[Pair{&a,&b},Pair{&c,&d}]}
  saved=pick(&t)
  d.close()
  assert(saved.n==3)
  saved.close()
  assert(trace==43&&count==2)
 assert(trace==4321&&count==4)
"""),
    _run("indexed_pointer_constant", """struct Pair: p,q *Leaf
struct Table: rows Pair[2]
ROW=1
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  c=Leaf{3}
  d=Leaf{4}
  t=Table{[Pair{&a,&b},Pair{&c,&d}]}
  t.rows[ROW].p.close()
  assert(trace==3 && count==1)
 assert(trace==3421 && count==4)
"""),
    _run("indexed_pointer_nested", """struct Slot: tag byte,p *Leaf
struct Row: slots Slot[2]
struct Table: rows Row[2]
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  c=Leaf{3}
  d=Leaf{4}
  t=Table{[Row{[Slot{7,&a},Slot{8,&b}]},Row{[Slot{9,&c},Slot{6,&d}]}]}
  t.rows[1].slots[0].p.close()
  assert(trace==3 && count==1)
 assert(trace==3421 && count==4)
"""),
    _check("indexed_pointer_stale", """struct Pair: p,q *Leaf
f() uses state panic:
 a=Leaf{1}
 b=Leaf{2}
 c=Leaf{3}
 d=Leaf{4}
 rows=[Pair{&a,&b},Pair{&c,&d}]
 rows[1].q.close()
 record(d.n)
""", "err:E123", must_contain=("use of closed/freed variable 'd'",)),
    _check("indexed_pointer_ambiguous", """struct Pair: p,q *Leaf
f(i uint) uses state panic:
 a=Leaf{1}
 b=Leaf{2}
 c=Leaf{3}
 d=Leaf{4}
 rows=[Pair{&a,&b},Pair{&c,&d}]
 rows[i].q.close()
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("indexed_pointer_with_chain", """struct Cell: p,q *Leaf
struct Row: tag byte,slots Cell[2]
struct Table: rows Row[2]
pick(i,j uint) uses state panic:
 a=Leaf{1}
 b=Leaf{2}
 c=Leaf{3}
 d=Leaf{4}
 e=Leaf{5}
 w=Leaf{6}
 y=Leaf{7}
 z=Leaf{8}
 h=Table{[Row{7,[Cell{&a,&b},Cell{&c,&d}]},Row{8,[Cell{&e,&w},Cell{&y,&z}]}]}
 h.rows[0].slots[1].q=&b
 h.rows[1].slots[0].q=&b
 h.rows[1].slots[1].q=&b
 with &h.rows[i]
 with &slots[j]
 q.close()
 assert(trace==2 && count==1)
main() uses state panic:
 pick(1,1)
 assert(trace==28765431 && count==8)
"""),
    _check("indexed_pointer_with_corner", """struct Cell: q *Leaf
struct Row: slots Cell[2]
f(i,j uint) uses state panic:
 a=Leaf{1}
 b=Leaf{2}
 c=Leaf{3}
 d=Leaf{4}
 rows=[Row{[Cell{&a},Cell{&b}]},Row{[Cell{&c},Cell{&d}]}]
 rows[0].slots[1].q=&a
 rows[1].slots[0].q=&a
 with &rows[i]
 with &slots[j]
 q.close()
""", "err:E123", must_contain=("ambiguous cleanup target",)),
    _run("indexed_pointer_copy", """struct Pair: p,q *Leaf
struct Table: rows Pair[2]
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  c=Leaf{3}
  d=Leaf{4}
  t=Table{[Pair{&a,&b},Pair{&c,&d}]}
  saved=t.rows[1].p
  t.rows[1].p=&a
  assert(saved.n==3 && t.rows[1].p.n==1)
  saved.close()
  assert(trace==3 && count==1)
 assert(trace==3421 && count==4)
"""),
    _run("indexed_pointer_getter", """struct Pair: p,q *Leaf
struct Link: row *Pair
struct Table: links Link[2]
pick(t *Table) *Leaf uses panic: t.links[1].row.p
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  c=Leaf{3}
  d=Leaf{4}
  left=Pair{&a,&b}
  right=Pair{&c,&d}
  t=Table{[Link{&left},Link{&right}]}
  saved=pick(&t)
  saved.close()
  assert(trace==3 && count==1)
 assert(trace==3421 && count==4)
"""),
    _check("indexed_pointer_slot", """struct Pair: p,q *Leaf
struct Table: rows Pair[2]
f() uses state panic:
 a=Leaf{1}
 b=Leaf{2}
 c=Leaf{3}
 d=Leaf{4}
 t=Table{[Pair{&a,&b},Pair{&c,&d}]}
 slot=&t.rows[1].p
 t.rows[1].p=&a
 record((*slot).n)
""", "err:E130", must_contain=("use of 'slot' invalidated by mutation of 't'",)),
    _run("indexed_pointer_staged", """struct Pair: p,q *Leaf
struct Rows: cells Pair[1]
main() uses state panic:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  pair=Pair{q=&a,p=&b}
  cells=[pair]
  h=Rows{cells=cells}
  saved=h.cells[0].p
  a.close()
  assert(saved.n==2 && trace==1 && count==1)
 assert(trace==12 && count==2)
"""),
    _check("indexed_pointer_changed", """struct Pair: p,q *Leaf
f() uses state panic:
 a=Leaf{1}
 b=Leaf{2}
 c=Leaf{3}
 pair=Pair{q=&a,p=&b}
 pair.p=&c
 cells=[pair]
 saved=cells[0].p
 c.close()
 record(saved.n)
""", "err:E130", must_contain=("use of 'saved' invalidated by mutation of 'c'",)),
    _run("pointer_field_snapshot", """struct Pair: p,q *Leaf
main() uses state:
 if true:
  a=Leaf{1}
  b=Leaf{2}
  t=Pair{q=&b,p=&a}
  saved=t.q
  t.q=&a
  assert(saved.n==2&&t.q.n==1)
  saved.close()
  assert(trace==2&&count==1)
 assert(trace==21&&count==2)
"""),
    _check("pointer_field_owner", """struct Pair: p,q *Leaf
f() uses state:
 a=Leaf{1}
 b=Leaf{2}
 t=Pair{&a,&b}
 saved=t.q
 b=Leaf{3}
 record(saved.n)
""", "err:E130", must_contain=("use of 'saved' invalidated by mutation of 'b'",)),
    _check("pointer_field_slot", """struct Pair: p,q *Leaf
f() uses state:
 a=Leaf{1}
 b=Leaf{2}
 t=Pair{&a,&b}
 slot=&t.q
 t.q=&a
 record((*slot).n)
""", "err:E130", must_contain=("use of 'slot' invalidated by mutation of 't'",)),
    _check("pointer_field_twice", """struct Pair: p,q *Leaf
make(n uint) Leaf: Leaf{n}
f() uses state:
 a=Leaf{1}
 b=make(2)
 p=&b
 t=Pair{&a,p}
 saved=t.q
 saved.close()
 b.close()
""", "err:E123", must_contain=("double-close of already-closed 'b'",)),
    *[
        Case("owner_indexed_closed_read_bare_" + name, "temporal", "check", expected,
             """struct Item: n uint
Item.close(): _=n
struct Pair: a,ab Item
struct Box: rows Pair[2]
Box.get() uint: rows[0].a.n
Box.other() uint: self.rows[0].ab.n
Box.copied() uint:
 x=self.rows[0].ab.n
 return x
Box.selected() uint:
 x=rows[0].a.n
 return x
Box.both() uint:
 _=rows[0].a.n
 return rows[0].ab.n
Box.push(n uint): _=rows[0].a.n+n
inspect(h *Box) uses panic:
 h.rows[0].a.close()
 """ + call + "\n", selfhost_strict=True)
        for name, expected, call in (
            ("receiver", "err:E123", "_=h.get()"),
            ("temporary", "pass", "_=h.copied()"),
            ("temporary_closed", "err:E123", "_=h.selected()"),
            ("early_read", "err:E123", "_=h.both()"),
            ("sibling", "pass", "_=(*h).other()"),
            ("push", "err:E123", "h.push(1)"),
        )
    ],
    Case("owner_indexed_closed_read_alias", "temporal", "check", "err:E123",
         """struct Leaf: n uint
Leaf.close(): _=n
struct Pair: a *Leaf,b Leaf
Pair.other() uint: b.n
inspect(c *Pair):
 c.a=&c.b
 c.a.close()
 _=c.other()
""", must_contain=("use of closed field 'c'",), selfhost_strict=True),
    Case("owner_indexed_closed_read_fstr", "temporal", "check", "pass",
         """import std/str
struct Pair: a,b str.Buf
struct Box: grid Pair[2][2]
inspect(h *Box,i uint) uses alloc panic:
 h.grid[0][1].a.close()
 h.grid[i][1].b.push(f"x={i}")
 h.grid[i][0].a.push(f"x={i}")
""", selfhost_strict=True),
    Case("owner_indexed_closed_read_address", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a,ab Cell
inspect(rows *Row[2],i uint) uses panic:
 (*rows)[0].a.close()
 _=(&(*rows)[i].ab).n
 _=(&(*rows)[i].a).n
""", must_contain=("use of closed field 'rows[].a.n'",), selfhost_strict=True),
    Case("owner_indexed_closed_read_argument", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a,b Cell
struct Box: rows *Row[2]
get(c *Cell) uint: c.n
inspect(h *Box,i uint) uses panic:
 (*h.rows)[0].a.close()
 _=get(&(*h.rows)[i].b)
 _=get(&(*h.rows)[i].a)
""", must_contain=("use of closed field 'h.rows[].a'",), selfhost_strict=True),
    Case("owner_indexed_closed_read_root_slice", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
inspect(rows *Cell[2]) uses panic:
 (*rows)[0].close()
 _=(*rows)[..][0].n
""", selfhost_strict=True),
    Case("owner_indexed_closed_read_with", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a Cell, other uint
struct Box: rows Row[2]
inspect(h *Box,i uint) uses panic:
 with &h.rows[i]
 h.rows[0].a.close()
 other=0
 _=h.rows[0].a.n
""", must_contain=("use of closed field 'h.rows[0].a.n'",), selfhost_strict=True),
    Case("owner_indexed_closed_read_after_store", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a,b Cell
struct Box: rows Row[2]
inspect(h *Box,i uint) uses panic:
 h.rows[0].a.close()
 h.rows[i].b.n=0
 _=h.rows[0].a.n
""", must_contain=("use of closed field 'h.rows[0].a.n'",), selfhost_strict=True),
    Case("owner_indexed_closed_read_open", "temporal", "check", "pass",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a,ab Cell
struct Box: grid Row[11][11]
get(c *Cell) uint: c.n
inspect(h *Box,i,j uint) uses panic:
 with &h.grid[i][j]
 h.grid[10][1].a.close()
 ab.n=0
 h.grid[i][j].ab.n=0
 _=get(&h.grid[i][j].ab)
 _=(&h.grid[i][j]).ab.n
 _=((&h.grid[i][j]) as *Row).ab.n
 _=h.grid[1][j].a.n
""", selfhost_strict=True),
    Case("owner_indexed_closed_read_cast", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a,ab Cell
struct Box: grid Row[11][11]
inspect(h *Box,i,j uint) uses panic:
 h.grid[10][1].a.close()
 _=((&h.grid[i][j]) as *Row).a.n
""", must_contain=("use of closed field 'h.grid[][].a.n'",), selfhost_strict=True),
    Case("owner_indexed_closed_read_subscript", "temporal", "check", "err:E123",
         """struct Cell: n uint
Cell.close(): _=n
struct Row: a,b Cell
struct Box: rows Row[2]
inspect(h *Box) uses panic:
 h.rows[0].a.close()
 _=h.rows[h.rows[0].a.n].b.n
""", must_contain=("use of closed field 'h.rows[0].a.n'",), selfhost_strict=True),
    *[
        Case("owner_indexed_closed_read_" + name, "temporal", "check", expected,
             """struct Item: data uint[2]
Item.close(): _=data[0]
Item.read() uint: data[0]
struct Pair: a,b Item
Pair.read() uint: a.data[0]
inspect(rows *Pair[2],i uint) uses panic:
 (*rows)[0].a.close()
 _=(*rows)""" + path + "\n", selfhost_strict=True)
        for name, expected, path in (
            ("sibling", "pass", "[0].b.data[0]"),
            ("slice", "err:E123", "[0].a.data[..].len"),
            ("receiver", "err:E123", "[0].read()"),
            ("dynamic", "err:E123", "[i].a.data[0]"),
            ("dynamic_sibling", "pass", "[i].b.read()"),
        )
    ],
    *[
        Case("row_take_" + name, "temporal", "check", expected,
             """import std/vec
struct Row: cells vec.Vec<vec.Vec<uint>>
main() uses alloc:
 rows=vec.new<Row>()
 cells=vec.new<vec.Vec<uint>>()
 cells.push(vec.new<uint>())
 rows.push(Row{cells})
 row=rows.ref_mut(0)
 for i..row.cells.len:
  _=row.cells.ref_mut(i).take()
""" + change + """
 _=row.cells.len
""", selfhost_strict=True)
        for name, expected, change in (
            ("reuse", "pass", ""),
            ("grow", "err:E130", " rows.push(Row{vec.new<vec.Vec<uint>>()})"),
        )
    ],
]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", default=DEFAULT_SELFHOST)
    qq = os.path.abspath(parser.parse_args().qq)
    settings = dict(os.environ, QQ_STD=os.path.abspath(os.environ.get("QQ_STD", STD_DIR)))
    if not CASES or len({case.name for case in CASES}) != len(CASES):
        parser.error("expected a nonempty suite with distinct case names")
    failed = 0
    with TemporaryDirectory() as folder:
        for case in CASES:
            result = run_case(qq, "selfhost", case, folder, settings, allow_xfail=False)
            if not result.ok:
                failed += 1
                print(f"FAIL {case.name} {result.summary} {result.detail}")
    print(f"{len(CASES) - failed}/{len(CASES)} selfhost indexed owner reads cases passed")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
