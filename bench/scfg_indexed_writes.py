"""Indexed writes through captured and returned slices."""


def indexed_writes():
    for kind, ty, at in (("array", "str.Buf[2]", ""), ("slice", "[]str.Buf", ""), ("rows", "[][]str.Buf", "[0]")):
        for field in ("left", "right"):
            yield f"{kind}_capture_{field}", f"""import std/str
struct Batch: left,right {ty}
sample(p *Batch) uint uses alloc:
 v=p.{field}[0]{at}.as_str()
 reset=||: p.left[0]{at}.clear()
 reset()
 v.len
""", "E130" if field == "left" else None

    for field in ("left", "right"):
        yield "getter_" + field, f"""import std/str
struct Pair: left,right []str.Buf
identity(p *Pair) *Pair: p
column(p *Pair) []str.Buf: p.left
sample(p *Pair,i uint) uint uses alloc:
 q=identity(p)
 v=p.{field}[i].as_str()
 column(q)[i].clear()
 v.len
""", "E130" if field == "left" else None

    yield "retained_other_row", """struct Entry: label str
struct Table: left,right [][]Entry
sample(p *Table) uint:
 p.left[1]=p.right[0]
 row=p.left[0]
 p.left[0][0].label="kept"
 row[0].label.len
""", "E130"

    for field in ("left", "right"):
        yield "returned_row_" + field, f"""struct Entry: label str
struct Table: left,right [][]Entry
rows(p *Table) [][]Entry: p.left
sample(p *Table) uint:
 saved=p.{field}[0]
 rows(p)[0][0].label="next"
 saved[0].label.len
""", "E130" if field == "left" else None

    batch = """struct Cell: text str
struct Row: cells []Cell
struct Batch: rows,source,other []Row
sample(p *Batch) uint:
"""
    # Replacing one row's cells and replacing the whole descriptor both retain the source.
    borrow = "p.rows[0].cells=p.source[0].cells"
    for kind, store in (("origin", borrow), ("rebound", "p.rows=p.source")):
        for field in ("rows", "source", "other"):
            yield f"row_{kind}_{field}", batch + f""" {store}
 rows=p.rows
 first=rows[0]
 p.{field}[0].cells[0].text=""
 first.cells[0].text.len
""", "E130" if field != "other" else None

    # A copied pointer must carry the backing of the row it writes through.
    for field in ("source", "other"):
        yield f"row_pointer_{field}", batch + f""" {borrow}
 alias=p
 first=p.{field}[0]
 alias.rows[0].cells[0].text=""
 first.cells[0].text.len
""", "E130" if field == "source" else None

    # The unselected sibling of a pointer field can have a different owner.
    for root in ("input", "other"):
        yield f"nested_pointer_{root}", """struct Cell: text str
struct Table: rows [][]Cell
struct Box: child,next *Table
rows(p *Box) [][]Cell: p.child.rows
sample(p *Box,input,other *Table) uint:
 alias=p
 p.child=input
 alias.next=other
""" + f""" held={root}.rows[0]
 rows(alias)[0][0].text=""
 held[0].text.len
""", "E130" if root == "input" else None
