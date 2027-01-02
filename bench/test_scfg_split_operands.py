#!/usr/bin/env python3
"""Check split slices beside computed scalar arguments."""
import argparse
from collections import Counter
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import matching_results, parse_compilers
    from .test_scfg_cutover_gate import ROOT, check
else:
    from scfg_test_args import matching_results, parse_compilers
    from test_scfg_cutover_gate import ROOT, check


def receiver_cases():
    row = """struct Row: n int
Row.add(other *Row):
 n+=other.n
 other.n+=1
Row.read(other const *Row):
 n+=other.n
Row.fill(other []Row):
 n+=other[0].n
 other[0].n+=1
"""
    for label, guard, reject in (
        ("unknown", "", True),
        ("equal", " if i!=j: return\n", True),
        ("distinct", " if i==j: return\n", False),
        ("changed", " if i==j: return\n j=i\n", True),
    ):
        args = "apply(rows []Row,i,j uint):\n" + guard
        yield "receiver_" + label, row + args + " rows[i].add(&rows[j])\n", reject
    setup = row + "apply():\n rows Row[4]\n"
    for label, call, reject in (
        ("read", "rows[0].read(&rows[0])", True),
        ("separate", "rows[0].read(&rows[1])", False),
        ("inside", "rows[1].fill(rows[..2])", True),
        ("outside", "rows[2].fill(rows[..2])", False),
        ("saved", "p.add(&rows[0])", True),
        ("next", "p.add(&rows[1])", False),
        ("backing", "part[0].add(&rows[0])", True),
    ):
        init = ""
        if label in ("saved", "next"):
            init = " p=&rows[0]\n"
        elif label == "backing":
            init = " part=rows[..]\n"
        yield "receiver_" + label, setup + init + " " + call + "\n", reject


def table_cases():
    # The saved slice and the replacement slice still address the same array.
    setup = """iface Step: bump()
struct Cell: n uint
Cell.bump(): n++
observe(x Step,y const *Cell):
 x.bump()
 _=y.n
write(v []Step,x Step):
 v[0]=x
sample(a,b,c,z Cell,flag bool):
 rows Step[2]=[&a,&b]
 part=rows[1..]
 saved=part
"""
    prefix = setup + """ cb=|| { write(saved,&z) }
 part=rows[..]
"""
    for name, invoke, selected, alias in (
        ("view", "cb()", "part[1]", True),
        ("array", "if flag: cb()", "rows[1]", True),
        ("dormant", "", "part[1]", False),
    ):
        call = f" {invoke}\n" if invoke else ""
        yield "captured_table_" + name, prefix + call + f" observe({selected},&z)\n", alias

    replaced = setup + """ newer Step[1]=[&z]
 fresh=newer[..]
 cb=|| { saved=fresh }
 cb()
"""
    yield "replace_descriptor", replaced + " observe(rows[1],&z)\n", False
    yield "read_descriptor", replaced + " observe(saved[0],&z)\n", True

    fields = "struct Pair: hot,cold []Step\n" + setup + """ other Step[1]=[&c]
 pair=Pair{hot=saved,cold=other[..]}
 cb=|| { write(pair.hot,&z) }
 cb()
"""
    for label, target, hit in (("same", "rows[1]", True), ("sibling", "other[0]", False)):
        yield "captured_pair_" + label, fields + f" observe({target},&z)\n", hit
    # A callback can replace the entire pair before a second one stores
    # through a field. Only the selected slice receives the value.
    replace = fields.replace(" cb=", """ fresh Step[1]=[&d]
 next=Pair{hot=fresh[..],cold=other[..]}
 set=|| { pair=next }
 if flag: set()
 cb=""").replace("a,b,c,z Cell", "a,b,c,d,z Cell")
    for label, table, hit in (("old", "rows[1]", True), ("new", "fresh[0]", True),
                              ("sibling", "other[0]", False)):
        yield "replace_pair_" + label, replace + f" observe({table},&z)\n", hit
    dormant = replace.replace(" if flag: set()\n", "")
    yield "uncalled_pair", dormant + " observe(fresh[0],&z)\n", False

    literal = replace.replace(" next=Pair{hot=fresh[..],cold=other[..]}\n", "")
    literal = literal.replace("pair=next", "pair=Pair{hot=fresh[..],cold=other[..]}")
    yield "constructed_pair", literal + " observe(fresh[0],&z)\n", True

    # A constructed result can reorder the two fields even when its type is unchanged.
    flipped = "flip(x Pair) Pair: Pair{hot=x.cold,cold=x.hot}\n" + replace.replace("pair=next", "pair=flip(next)")
    yield "reordered_pair", flipped + " observe(other[0],&z)\n", True
    visible = replace.replace("set=|| { pair=next }", "set=|x Pair| { pair=x }")
    visible = visible.replace("flag: set()", "flag: set(next)")
    visible = visible.replace("a,b,c,d,z", "a,b,c,d,e,z")
    visible = visible.replace(" next=Pair{hot=fresh[..],cold=other[..]}", """ more Step[1]=[&e]
 next=Pair{hot=fresh[..],cold=more[..]}""")
    yield "visible_pair", visible + " observe(fresh[0],&z)\n", True
    yield "visible_sibling", visible + " observe(more[0],&z)\n", False

    explicit = fields.replace("cb=|| { write(pair.", "cb=|x Pair| { write(x.").replace(" cb()", " cb(pair)")
    yield "argument_table", explicit + " observe(rows[1],&z)\n", True
    yield "argument_sibling", explicit + " observe(other[0],&z)\n", False
    pointer = fields.replace(" cb=|| { write(pair.", " ref=&pair\n cb=|| { write(ref.")
    yield "captured_pointer", pointer + " observe(rows[1],&z)\n", True

    both = pointer.replace("write(ref.hot,&z)", "write(ref.hot,&z); write(ref.cold,&z)")
    yield "captured_fields", both + " observe(other[0],&z)\n", True

    # A returned record can carry the new table only on its enclosing value.
    rebinding = " if flag: pair=wrap(Pair{hot=other[..],cold=saved})\n cb="
    joined = "wrap(x Pair) Pair: x\n" + fields.replace(" cb=", rebinding)
    yield "captured_join", joined + " observe(other[0],&z)\n", True


def escape_cases():
    base = """iface Step: bump()
struct Cell: n uint
Cell.bump(): n++
write(v []Step,x Step):
 v[0]=x
sample(out []Step,incoming *Cell):
 a=Cell{n=42}
 saved=out[..]
"""
    call = " cb=|| { write(saved,&a) }\n cb()\n"
    yield "borrow_capture", base + call, "E122"
    yield "copy_capture", base + call.replace("&a", "incoming"), False
    yield "copied_slice", base.replace("out[..]", "out") + call, "E122"
    yield "local_table", base.replace(" saved=out[..]", " rows Step[1]=[incoming]\n saved=rows[..]") + call, False
    yield "nested_borrow", base + " cb=|| { f=|| { write(saved,&a) }; f() }\n cb()\n", "E122"

    # A local array in one field cannot stand in for an incoming sibling.
    pair = "struct Pair: left,right []Step\n" + base + """ rows Step[1]=[incoming]
 p=Pair{left=saved,right=rows[..]}
"""
    for label, field, expected in (("incoming", "left", "E122"), ("local", "right", False)):
        body = f" cb=|| {{ v=p.{field}; write(v,&a) }}\n cb()\n"
        yield "copy_field_" + label, pair + body, expected
    # The input may reach the selected slice through its enclosing record.
    incoming = "struct Pair: hot,cold []Step\n" + base.split("sample(")[0] + """sample(input Pair,x,y *Cell,flag bool):
 a=Cell{n=42}
 rows Step[1]=[x]
 other Step[1]=[y]
 pair=Pair{hot=rows[..],cold=other[..]}
 if flag: pair=input
 cb=|| { write(pair.hot,&a) }
 cb()
"""
    yield "record_input", incoming, "E122"
    yield "record_local", incoming.replace(" if flag: pair=input\n", ""), False
    replaced = incoming.replace(" if flag: pair=input", " set=|| { pair=input }\n if flag: set()")
    yield "captured_pair_input", replaced, "E122"
    yield "uncalled_pair_input", replaced.replace(" if flag: set()\n", ""), False

    holder = "struct Holder: rows Step[2]\n" + base.replace("out []Step", "h *Holder")
    holder = holder.replace(" saved=out[..]", """ local Step[1]=[incoming]
 saved=local[..]
 set=|| { saved=h.rows[..] }
 set()""")
    yield "holder_input", holder + call, "E122"
    yield "holder_unset", holder.replace(" set()\n", "") + call, False

    record = """struct Box: p *uint
struct Record: rows []Box,ns uint[1]
sample(out []Box):
 r=Record{rows=out,ns=[42]}
 cb=|| { r.rows[0]=Box{p=&r.ns[0]} }
 cb()
"""
    yield "field_in_record", record, "E122"
    body = "r.rows[0]=Box{p=&r.ns[0]}"
    yield "nested_record", record.replace(body, "f=|| { " + body + " }; f()"), "E122"
    rows = " rows Step[1]=[incoming]\n saved=rows[..]\n"
    saved = base.replace(" saved=out[..]\n", rows) + " set=|| { saved=out }\n"
    yield "replaced_descriptor", saved + " set()\n" + call, "E122"
    yield "uncalled_replacement", saved + call, False
    yield "stored_address", """struct Box: p *uint
sample(out []Box):
 a=42
 saved=out[..]
 cb=|| { x=Box{p=&a}; saved[0]=x }
 cb()
""", "E122"


def cases():
    yield from escape_cases()
    yield from table_cases()
    yield from receiver_cases()
    byte_split = """blend(dst bytes,src const []byte,bias int) int:
 if dst.len==0||src.len==0: return bias
 dst[0]=src[0]
 bias
shift(cut *uint) int:
 *cut=0
 2
apply(data bytes,cut uint,n int) int:
"""
    for label, expr, conflict in (
        ("bytes and computed scalar", "n+2", False),
        ("bytes and changed boundary", "shift(&cut)", True),
    ):
        yield label, byte_split + f" blend(data[..cut],data[cut..],{expr})\n", conflict

    prefix = """merge(left []int,right const []int,n int) int:
 if left.len==0||right.len==0: return n
 left[0]+=right[0]+n
 left[0]
gain(x int) int: x+1
bias() int: 3
f(mid uint,ok bool) int:
 x int[4]=[4,8,16,32]
"""
    for label, expr in (
        ("computed", "mid as int+3"),
        ("branch", "if ok: 3 else: 6"),
        ("nested", "(if ok: 3 else: 6)+3"),
        ("call", "gain(bias())"),
    ):
        for form, args, overlap in (
            ("direct", f"x[..mid],x[mid..],{expr}", False),
            ("named", f"n={expr},right=x[mid..],left=x[..mid]", False),
            ("overlap", f"x[..mid],x[0..],{expr}", True),
        ):
            yield f"{label}_{form}", prefix + f" merge({args})\n", overlap
    for label, expr in (
        ("write", "if ok { mid=0; 3 } else: 6"),
        ("increment", "if ok { mid++; 3 } else: 6"),
    ):
        yield label, prefix + f" merge(left=x[..mid],n={expr},right=x[mid..])\n", True

    extra = prefix.replace("n int) int:", "n int,extra int) int:").replace("right[0]+n", "right[0]+n+extra")
    for label, expr, conflict in (
        ("two_reads", "gain(1)", False),
        ("cast_write", "(if ok { mid=0; 1 } else: 0) as int", True),
        ("nested_write", "gain(if ok { mid=0; 1 } else: 0)", True),
    ):
        yield label, extra + f" merge(left=x[..mid],n=bias(),extra={expr},right=x[mid..])\n", conflict
    view = prefix.replace("n int) int:", "n int,extra const []int) int:")
    view = view.replace("right[0]+n", "right[0]+n+extra[0]") + " y int[2]=[1,2]\n"
    for label, bound, conflict in (
        ("read_bound", "0", False),
        ("computed_bound", "mid-mid+1", False),
        ("call_bound", "gain(0)", False),
        ("write_bound", "(if ok { mid=0; 1 } else: 0)", True),
    ):
        yield label, view + f" merge(left=x[..mid],n=bias(),extra=y[{bound}..],right=x[mid..])\n", conflict

    for label, expr, conflict in (
        ("cast_index", "x[0]", False),
        ("cast_branch", "if ok: x[1] else: 0", False),
        ("cast_only_write", "if ok { mid=0; 1 } else: 0", True),
    ):
        yield label, prefix + f" merge(left=x[..mid],n=({expr}) as int,right=x[mid..])\n", conflict
    writers = prefix.replace("right const []int", "right []int").replace(" left[0]+=", " right[0]+=1\n left[0]+=")
    for label, expr, conflict in (
        ("writers_cast", "(mid+1) as int", False),
        ("writers_call", "gain(1)", False),
        ("writers_write", "(if ok { mid=0; 1 } else: 0) as int", True),
    ):
        yield label, writers + f" merge(left=x[..mid],n={expr},right=x[mid..])\n", conflict

    field = """struct Packet: words int[4]
merge(l []int,r const []int): l[0]+=r[0]
split(p *Packet,i uint):
"""
    direct = " merge(p.words[..i],p.words[i..])\n"
    for name, args, conflict in (
        ("direct", "p.words[..i],p.words[i..]", False),
        ("named", "r=p.words[..i],l=p.words[i..]", False),
        ("gap", "p.words[..1],p.words[2..]", False),
        ("same", "p.words[..i],p.words[..i]", True),
        ("overlap", "p.words[..3],p.words[2..]", True),
    ):
        yield "field_" + name, field + f" merge({args})\n", conflict
    inner = field.replace("struct Packet:", "struct Packet: page Page\nstruct Page:")
    nested = direct.replace("p.words", "p.page.words")
    yield "inline_field", inner + nested, False
    yield "indirect_field", inner.replace("page Page", "page *Page") + nested, True
    yield "slice_field", field.replace("int[4]", "[]int") + direct, True
    yield "saved_field", field + " r=p.words[..i]\n i=0\n merge(r,p.words[i..])\n", True
    yield "addressed_bound", field + " a=&i\n _=*a\n" + direct, True
    writers = field.replace("r const []int): l[0]+=r[0]", "r []int) { l[0]+=r[0]; r[0]=0 }")
    yield "field_writers", writers + direct, False
    yield "field_writers_overlap", writers + direct.replace("[..i]", "[i..]"), True
    computed = field.replace("r const []int)", "r const []int,n int)").replace("+=r[0]", "+=r[0]+n")
    computed = computed.replace("i uint):", "i uint,ok bool):")
    for name, expr, conflict in (
        ("read", "if ok: 1 else: 0", False),
        ("write", "if ok { i=0; 1 } else: 0", True),
    ):
        yield "field_" + name, computed + f" merge(l=p.words[..i],n={expr},r=p.words[i..])\n", conflict
    pair = computed.replace("r const []int", "r []int").replace(": l[0]+=", ":\n r[0]+=1\n l[0]+=")
    for label, expr, right, reject in (
        ("branch", "if ok: 1 else: 0", "i..", False),
        ("read", "if ok: p.words[1] else: 0", "i..", False),
        ("changed", "if ok { i=0; 1 } else: 0", "i..", True),
        ("overlap", "if ok: 1 else: 0", "..i", True),
    ):
        args = f"r=p.words[..i],n={expr},l=p.words[{right}]"
        yield "field_pair_" + label, pair + f" merge({args})\n", reject
    triple = pair.replace("r []int,n", "r,x []int,n").replace("r[0]+=1", "x[0]+=1\n r[0]+=1")
    for bound, conflict in (("3..", False), ("2..", True)):
        args = f"p.words[..1],p.words[1..3],p.words[{bound}],if ok: 1 else: 0"
        yield "three_writers_" + bound, triple + f" merge({args})\n", conflict
    extra = field.replace("r const []int", "r,x const []int").replace("+=r[0]", "+=r[0]+x[0]")
    yield "field_extra_overlap", extra + " merge(p.words[..i],p.words[i..],p.words[..])\n", True
    yield "field_extra_disjoint", extra + " merge(p.words[..i],p.words[i..],p.words[i..])\n", False


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    failed = 0
    with tempfile.TemporaryDirectory(prefix="scfg_split_", dir=ROOT / "target") as folder:
        for total, (name, source, reject) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            results = [check(binary, path) for binary in binaries]
            code = "E132" if reject is True else reject
            expected = Counter([(code, len(source.splitlines()), 2)] if reject else [])
            if not matching_results(results) or results[0][:2] != (expected, 0):
                print("FAIL", name, [r[:2] for r in results], "expected", expected)
                failed += 1
    print(f"Split operands passed {total - failed}/{total} {mode} cases")
    return int(failed != 0)


if __name__ == "__main__":
    raise SystemExit(main())
