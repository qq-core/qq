#!/usr/bin/env python3
"""Check the backing of a view returned through a record or slice parameter."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_tuple_returns import sites
else:
    from scfg_test_args import parse_compilers
    from test_scfg_tuple_returns import sites


def getters():
    leaf = "view(p const *Row,key Fn(const *Row) str) str: key(p)"
    yield "callback", leaf, "view(&row,|p|p.left)", "a"
    relay = leaf + "\nrelay(key Fn(const *Row) str,p const *Row) str: view(key=key,p=p)"
    yield "relayed", relay, "relay(p=&row,key=|p|p.right)", "b"
    either = "read(p const *Row,f bool,key Fn(const *Row,bool) str) str: key(p,f)"
    yield "choice", either, "read(&row,flag,|p,f|if f: p.left else: p.right)", "ab"
    direct = "pick(i uint,r const *Row) str: r.right"
    yield "named", direct, "pick(r=&row,i=1)", "b"
    yield "temp", "read(x,y uint,r const *Row) str:\n v=r.left\n v", "read(1,2,&row)", "a"
    yield "generic", "get<T>(i uint,r const *Pair<T>) T: r.left", "get(1,&row)", "a"
    forward = direct + "\nrelay(p const *Wrap<Row>,i uint) str: pick(r=&p.inner,i=i)"
    yield "forward", forward, "relay(&outer,1)", "b"
    yield "nested", "pick(i uint,p const *Wrap<Row>) str: p.inner.left", "pick(1,&outer)", "a"
    yield "joined", "pick(f bool,r const *Row) str:\n if f: return r.left\n r.right", "pick(flag,&row)", "ab"
    pads = ",".join(f"p{i}" for i in range(64))
    args = ",".join(["1"] * 64)
    yield "wide", f"pick({pads} uint,r const *Row) str: r.right", f"pick({args},&row)", "b"
    yield "field", direct, "pick(1,&row)", "b"
    yield "slice", "pick(i uint,r const *Row) const []uint: r.right", "pick(1,&row)", "b"
    yield "bytes", "pick(i uint,r *Row) bytes: r.right", "pick(1,&row)", "b"


def exits():
    head = "pick(f bool,p const *Pair) str:"
    choose = "either(f bool,x,y const *Row) str: if f: x.left else: y.right"
    relay = "relay(p const *Pair,f bool) str: either(y=&p.b,f=f,x=&p.a)"
    partial = "either(f bool,x,y const *Row) str:\n if f: return x.left\n v=y.right\n v"
    branch = "take(i uint,p const *Pair) str: p.b.right\n" + head + "\n take(if f: 1 else: 2,p)"
    swap = "apply(x,y const *Row,key Fn(const *Row,const *Row) str) str: key(y,x)"
    predicate = ("choose(x,y const *Row,pred Fn(const *Row) bool,read Fn(const *Row) str) str:\n"
              " if pred(x): read(x) else: read(y)")
    for name, helper, call, owners in (
        ("predicate", predicate, "choose(&r.a,&r.b,|p|p.left.len>0,|p|p.right)", "bd"),
        ("swapped", swap, "apply(y=&r.b,key=|x,y|x.left,x=&r.a)", "c"),
        ("early", head + "\n if f: return p.a.left\n p.b.right", "pick(flag,&r)", "ad"),
        ("guard", head + "\n f else return p.b.left\n p.a.right", "pick(flag,&r)", "bc"),
        ("repeat", head + " if f: p.b.right else: p.b.right", "pick(flag,&r)", "d"),
        ("match", head + " match f { true: p.a.left, false: p.a.right }", "pick(flag,&r)", "ab"),
        ("slots", choose, "either(y=&r.b,x=&r.a,f=flag)", "ad"),
        ("relay", choose + "\n" + relay, "relay(&r,flag)", "ad"),
        ("partial", partial, "either(y=&r.b,x=&r.a,f=flag)", "ad"),
        ("operand", branch, "pick(flag,&r)", "d"),
    ):
        # The unresolved local keeps at least both possible owners.
        for owner in owners if name == "partial" else "abcd":
            code = f"""import std/str
struct Row: left,right str
struct Pair: a,b Row
{helper}
run(flag bool) uint uses alloc:
 use a=str.buf_from("one")
 use b=str.buf_from("two")
 use c=str.buf_from("three")
 use d=str.buf_from("four")
 r=Pair{{Row{{a.as_str(),b.as_str()}},Row{{c.as_str(),d.as_str()}}}}
 v={call}
 {owner}.clear()
 v.len
"""
            lines = code.splitlines()
            end = len(lines)
            col = lines[-4].index(owner + ".as_str()") + 1
            expected = [("E130", end, 2, end - 3, col, end - 1, 2)] if owner in owners else []
            yield f"{name}_{owner}", code, expected


def indexed_receivers():
    for label, ty, value in (
        ("mutable", "[]*str.Buf", "p"),
        ("const", "const []const *str.Buf", "p as const *str.Buf"),
    ):
        for target in "pq":
            code = f"""import std/str
read(r {ty}) str: r[0].as_str()
visit(p,q *str.Buf) uint:
 a=[{value}]
 line=read(a[..])
 {target}.clear()
 line.len
"""
            expected = [("E130", 7, 2, 4, 5, 6, 2)] if target == "p" else []
            yield f"indexed_{label}_{target}", code, expected
    head = "import std/str\nread(r []*str.Buf) str: r[0].as_str()\n"
    for target in "rs":
        code = head + f"""visit(r,s []*str.Buf) uint:
 line=read(r)
 {target}[0].clear()
 line.len
"""
        expected = [("E130", 6, 2, 4, 12, 5, 2)] if target == "r" else []
        yield f"indexed_slice_{target}", code, expected
    local = head + """visit() str uses alloc:
 b=str.buf_from("hello")
 a=[&b]
 read(a[..])
"""
    yield "indexed_local", local, [("E122", 3, 1, 6, 7, 3, 1)]
    # Updating a map value in place does not tie the returned index to the pending list.
    yield "indexed_value", """import std/vec
import std/map
struct Index: mods Vec<map.StrMap>
note(name str,owners *Index,pending *Vec<uint>) uses alloc:
 owners.mods[0].set(name,1)
 pending.push(0)
visit(name str) Index uses alloc:
 owners=Index{vec.new<map.StrMap>()}
 owners.mods.push(map.str_new())
 use pending=vec.new<uint>()
 note(name,&owners,&pending)
 note(name,&owners,&pending)
 owners
""", []


def projected_inputs():
    # A mutable global keeps the wrapper's callback summary open.
    head = """mut cursor uint=0
struct Label: front,back const []byte
struct Entry: data Label
"""
    wrapper = "choose(item const *Entry,read Fn(const *Entry) const []byte) const []byte: read(item)\n"
    setup = """ first byte[4]=[1,2,3,4]
 second byte[4]=[5,6,7,8]
 sample=Entry{data=Label{front=first[..] back=second[..]}}
"""

    def source(body, end, result="uint", functions=wrapper):
        call = f"choose(read=|s|{body},item=&sample)"
        return f"{head}{functions}scan() {result}:\n{setup} chosen={call}\n {end}\nmain() int: 0\n"

    sibling = "second[0]=0\n return chosen.len"
    front = "s.data.front"
    either = "if s.data.front.len>0: s.data.front else: s.data.back"
    back = ("E130", 11, 9, 8, 47, 10, 2)
    yield "open_sibling", source(front, sibling), []
    yield "open_selected", source(front, "first[0]=0\n return chosen.len"), [("E130", 11, 9, 8, 32, 10, 2)]
    yield "open_return", source(front, "return chosen", "const []byte"), [("E122", 10, 2, 8, 32, 10, 2)]
    yield "open_either", source(either, sibling), [back]
    yield "open_partial", source(either + "[..]", sibling), [("E122", 9, 9, 9, 87, 9, 9), back]

    leaf = "leaf(item const *Entry,pick bool=true) const []byte: if pick: item.data.front else: item.data.front\n"
    read = "read(item const *Entry) const []byte: leaf(item)\n"
    plain = f"{head}{leaf}{read}scan() uint:\n{setup} chosen=read(&sample)\n {sibling}\nmain() int: 0\n"
    yield "getter_default", plain, []
    yield "open_default", source("leaf(s)", "return chosen.len", functions=leaf + wrapper), [("E122", 10, 9, 10, 37, 10, 9)]
    yield "open_explicit", source("leaf(s,true)", "return chosen.len", functions=leaf + wrapper), []


def cases():
    yield from projected_inputs()
    yield from indexed_receivers()
    yield from exits()
    for name, helper, call, owners in getters():
        array = name == "slice"
        ty = "const []uint" if array else "bytes" if name == "bytes" else "str"
        setup = [" a=[1,2]", " b=[3,4]"] if array else [' use a=str.buf_from("one")', ' use b=str.buf_from("two")']
        effect = "" if array else " uses alloc,mem" if ty == "bytes" else " uses alloc"
        fields = ",".join(f"p{i}" for i in range(64)) + " uint, " if name == "field" else ""
        types = [f"struct Row: {fields}left,right {ty}"]
        row = "Row"
        if name == "generic":
            types = ["struct Pair<T>: left,right T"]
            row = "Pair<str>"
        suffix = "[..]" if array else ".as_str()"
        views = [x + suffix for x in "ab"]
        if ty == "bytes":
            views = [f"bytes({v})" for v in views]
        record = f"{row}{{left={views[0]} right={views[1]}}}"
        binding = " row=" + record
        if name in ("forward", "nested"):
            types.append("struct Wrap<T>: inner T")
            binding = f" outer=Wrap<Row>{{{record}}}"
        lines = ([] if array else ["import std/str"]) + types + helper.splitlines()
        lines.extend([f"run(flag bool) uint{effect}:", *setup, binding, f" v={call}"])
        for owner in "ab":
            mutation = f" {owner}[0]=0" if array else f" {owner}.clear()"
            code = "\n".join([*lines, mutation, " v.len", ""])
            end = len(code.splitlines())
            expected = []
            if owner in owners:
                col = binding.index(owner + suffix) + 1
                expected.append(("E130", end, 2, end - 3, col, end - 1, 2))
            yield f"{name}_{owner}", code, expected


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_parameter_returns_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(code, encoding="utf-8")
            results = [sites(tool, path) for tool in tools]
            if all(rows == expected for rows in results):
                passed += 1
            else:
                print("FAIL", name, results, "expected", expected)
    print(f"Parameter returns passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
