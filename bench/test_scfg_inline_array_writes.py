#!/usr/bin/env python3
"""Check records with independently borrowed and updated inline array fields."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import check
else:
    from test_scfg_cutover_gate import check


ROW = "struct Row: left,right uint[2]\n"


def cases():
    def issue(body, field="left", decl=ROW, call="update(i,r)", member=""):
        return f"""{decl}update(i uint,r *Row):
 {body}
read(r *Row,i uint) uint:
 keep=r.{field}[:]
 {call}
 keep[0]{member}
"""

    yield "sibling", issue("r.right[i]=7"), False
    yield "observed", issue("r.left[i]=7"), True
    yield "other_element", issue("r.left[1]=7"), True
    yield "increment", issue("r.right[i]++"), False
    cell = "struct Cell: x uint\nstruct Item: cell Cell\nstruct Row: left,right Item[2]\n"
    for field, rejects in (("left", True), ("right", False)):
        target = f"r.{field}"
        write = f"{target}[i].cell.x=7"
        yield "member_" + field, issue(write, decl=cell, member=".cell.x"), rejects
        inc = f"{target}[:][i].cell.x++"
        yield "slice_" + field, issue(inc, decl=cell, member=".cell.x"), rejects
        helper = cell + f"put(r *Row,i uint): {write}\n"
        relay = issue("put(i=i,r=r)", decl=helper, member=".cell.x")
        yield "forward_" + field, relay, rejects
    borrowed = cell.replace("Item[2]", "[]Item")
    yield "slice_storage", issue("r.left[i].cell.x++", decl=borrowed, member=".cell.x"), True
    branch = "if i==0: r.right[0]=2\n else: "
    yield "both_siblings", issue(branch + "r.right[1]=3"), False
    yield "other_path", issue(branch + "r.left[0]=3"), True
    yield "replacement", issue(branch + "*r=Row{}"), True
    yield "rebound", issue("other=Row{}\n if i==0: r=&other\n r.right[i]=7"), True
    yield "borrowed_storage", issue("r.right[i]=7", decl="struct Row: left,right []uint\n"), True
    yield "loaded_pointer", issue("(*r.link)[i]=7", decl="struct Row: left uint[2],link *uint[2]\n"), True
    nested = "struct Pair: left,right uint[2]\nstruct Row: cell Pair\n"
    yield "nested", issue("r.cell.right[i]=7", "cell.left", nested), False
    relay = nested + "put(p *Pair,i uint): p.right[i]=7\n"
    for name, field, rejects in (("relay", "left", False), ("relay_observed", "right", True)):
        yield name, issue("put(i=i,p=&r.cell)", "cell." + field, relay), rejects
        yield name + "_cast", issue("put((&r.cell) as *Pair,i)", "cell." + field, relay), rejects
        yield name + "_address", issue("(&r.cell).right[i]=7", "cell." + field, nested), rejects
    mixed = relay.replace("cell Pair", "cell Pair,items Pair[2]")
    write = "r.cell.right[i]=7\n put(&r.items[i],i)"
    yield "unresolved_after_store", issue(write, "cell.left", mixed), True
    indirect = relay.replace("cell Pair", "cell Pair,link *Pair")
    yield "forwarded_load", issue("put((&*r.link) as *Pair,i)", "cell.left", indirect), True
    inner = "struct Item: n uint[2]\nstruct Row: left uint[2],right Item[2]\n"
    yield "element_field", issue("r.right[i].n=[7,8]", decl=inner), False
    forwarded = inner + "put(p *Item): p.n=[7,8]\n"
    yield "element_address", issue("put(&r.right[i])", decl=forwarded), True
    for kind, field in (("borrowed", ",text str"), ("owning", "")):
        close = "Item.close() {}" if kind == "owning" else ""
        record = inner.replace("n uint[2]", "n uint[2]" + field) + close + "\n"
        yield kind + "_element", issue("r.right[i].n[0]=7", decl=record), True
    matrix = "struct Row: left uint[2],right uint[2][2]\n"
    yield "matrix", issue("r.right[0][i]=7", decl=matrix), False

    # A returned pointer can be read after the call. A slice taken before it is stale.
    link = ROW + """struct Link: row *Row
update(i uint,r *Row) *Row:
 r.right[i]=7
 r
read(link *Link,i uint) uint:
"""
    call = " result=update(r=link.row,i=i)\n"
    yield "returned_pointer", link + call + " result.right[0]\n", False
    yield "prior_slice", link + " keep=link.row.right[:]\n" + call + " keep[0]\n", True
    saved = link + call + " keep=result.right[:]\n"
    yield "later_write", saved + " link.row.right=[4,5]\n keep[0]\n", True

    fields = ",".join(f"f{i}" for i in range(9))
    wide = f"struct Row: left,{fields} uint[2]\n"
    stores = [f"r.f{j}[i]=7" for j in range(9)]
    yield "eight_paths", issue("\n ".join(stores[:-1]), decl=wide), False
    yield "nine_paths", issue("\n ".join(stores), decl=wide), True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    compiler = parser.parse_args().qq.resolve()
    count = 0
    with tempfile.TemporaryDirectory(prefix="scfg_inline_arrays_") as folder:
        directory = Path(folder)
        for name, source, rejects in cases():
            path = directory / (name + ".qq")
            path.write_text(source, encoding="utf-8")
            observed, other, _ = check(compiler, path)
            expected = Counter([("E130", len(source.splitlines()), 2)] if rejects else [])
            if observed != expected or other:
                raise AssertionError((name, expected, observed, other))
            count += 1
    print(f"PASS {count} inline array write cases")


if __name__ == "__main__":
    main()
