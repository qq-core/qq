#!/usr/bin/env python3
"""Check the origin and invalidation of unpacked return fields."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .scfg_cutover_report import check_fixture_paths, check_report
    from .scfg_test_args import parse_compilers
else:
    from scfg_cutover_report import check_fixture_paths, check_report
    from scfg_test_args import parse_compilers


SOURCE = """import std/str
pair(a,b str) (str,str): (a,b)
flip<T>(x,y T) (T,T): (y,x)
twice(a,b str) (str,str): (a,a)
fixed(a str) (str,str): (a,"text")
first<T>(a T,n uint) (T,uint): (a,n)
probe(a,b *str.Buf,flag bool) uint uses alloc:
"""


def view_origins():
    head = "split(a,b bytes) (str,str):\n"
    main = "main():\n x byte[8]\n y byte[8]\n"
    pair = " (a as str,b as str)\n"
    early = " temp=if a.len==0: return (b as str,a as str) else: (a as str,b as str)\n"
    change = " view=a\n if a.len>1: view=b\n (view as str,b as str)\n"
    local = " if a.len>1:\n  view=a[..]\n  return (view as str,b as str)\n view=a[1..]\n (view as str,b as str)\n"
    for name, body, both in (
        ("initializer_exit", early + pair, True),
        ("branch_assignment", change, True),
        ("scoped_view", local, False),
        ("array_input", pair, False),
    ):
        args = "x,y" if name == "array_input" else "x[..],y[..]"
        source = head + body + main + f" v,_=split({args})\n"
        line = len(source.splitlines())
        for owner in "xy":
            code = source + f" {owner}[0]=1\n _=v[0]\n"
            col = 12 if owner == "x" else 18
            expected = [("E130", line+2, 4, line, col, line+1, 2)] if both or owner == "x" else []
            yield f"{name}_{owner}", code, expected


def aggregate_backing():
    pair = "pair(v bytes) (str,uint): (v[..] as str,v.len)\n"
    get = "get() str:\n row byte[8]\n data,_=pair(row[..])\n data\n"
    yield "slice_escape", pair + get, [("E122", 2, 1, 4, 14, 2, 1)]
    read = "main():\n row byte[8]\n data,_=pair(row[..3])\n row[0]=1\n _=data[0]\n"
    yield "implicit_view", pair.replace(" as str", "") + read, [("E130", 6, 4, 4, 14, 5, 2)]
    early = "pair(v bytes) (str,uint):\n if v.len<3: return (v[..] as str,0)\n (v[1..] as str,v.len)\n"
    yield "early_view", early + read, [("E130", 8, 4, 6, 14, 7, 2)]

    buffers = "main():\n x byte[8]\n y byte[8]\n"
    selected = " v,_=relay(x[..],y[..])\n"
    take = "take(left,right str) (str,str): (right,left)\n"
    relay = "relay(x,y bytes) (str,str): take(right=x[1..x.len],left=y[..])\n"
    nested = "relay(x,y bytes) (str,str): (read(x),read(y))\n"
    single = "read(v bytes) str: v[..] as str\n"
    literal = ' v,_=take(right=x[..],left="fixed")\n'
    parts = "struct Parts: a,b bytes\n"
    field = "relay(p Parts) (str,str): (p.a[..] as str,p.b[..] as str)\n"
    unpack = " v,_=relay(Parts{a=x[..] b=y[..]})\n"
    for label, source, line, col in (
        ("forwarded_bounds", take + relay + buffers + selected, 6, 12),
        ("view_call", single + nested + buffers + selected, 6, 12),
        ("literal_input", take + buffers + literal, 5, 17),
        ("inline_input", parts + field + buffers + unpack, 6, 20),
    ):
        for owner in "xy":
            expected = [("E130", line+2, 4, line, col, line+1, 2)] if owner == "x" else []
            yield f"{label}_{owner}", source + f" {owner}[0]=1\n _=v[0]\n", expected

    split = "split(a,b bytes) (str,str): (a[..] as str,b[..] as str)\n"
    either = """either(a,b bytes) (str,str):
 if a.len>1: return (a[1..] as str,b[..] as str)
 (b[..] as str,a[..] as str)
"""
    for reverse in (False, True):
        first, second = ("split", "either") if reverse else ("either", "split")
        branch = f" t={first}(x[..],y[..])\n if x[0]>0: t={second}(x[..],y[..])\n v,_=t\n"
        for owner in "yz":
            code = split + either + buffers + " z byte[8]\n" + branch + f" {owner}[0]=1\n _=v[0]\n"
            line, col = (10, 28) if reverse else (9, 17)
            expected = [("E130", 13, 4, line, col, 12, 2)] if owner == "y" else []
            yield f"joined_{first}_{owner}", code, expected


def incoming_slices():
    shared = """import std/str
struct Pair: first,second []str.Buf
pair(first,second []str.Buf) Pair: Pair{first,second}
reset(item *str.Buf) uses alloc mem: item.clear()
total(p Pair) uint: p.first.len+p.second.len
check(a,b,c []str.Buf,i uint) uint uses alloc mem:
"""
    call = " rec=pair(second=a,first=b)\n"
    for owner, col in (("a", 18), ("b", 26)):
        code = shared + call + f" {owner}[i].clear()\n total(rec)\n"
        yield f"whole_{owner}", code, [("E130", 9, 8, 7, col, 8, 2)]
        for field, source, setup, line in (
            ("rec.first", "b", "", 8),
            ("copy.second", "a", " copy=rec\n", 9),
        ):
            code = shared + call + setup + f" view={owner}[i].as_str()\n reset(&{field}[i])\n view.len\n"
            site = ("E130", line + 2, 2, line, 7, line + 1, 2)
            yield f"incoming_{source}_{owner}", code, [site] if owner == source else []
    for label, setup in (("addressed", " _=&b\n"), ("rebound", " b=c\n")):
        code = shared + setup + call
        code += " view=a[i].as_str()\n reset(&rec.first[i])\n view.len\n"
        yield label, code, [("E130", 11, 2, 9, 7, 10, 2)]


def cases():
    yield from incoming_slices()
    yield from aggregate_backing()
    yield from view_origins()
    for name, helper, call in (
        ("input", "pack(x const *str.Buf) (const *str.Buf,int): (x,1)", "pack(&a)"),
        ("field", "pack(x *str.Buf) (const *str.Buf,int): (x,1)", "pack(&a)"),
        ("local", "pack(x *str.Buf) (const *str.Buf,int):\n p const *str.Buf=x\n (p,1)", "pack(&a)"),
        ("nested", "pack(x const *str.Buf) (const *str.Buf,int): (x,1)\nwrap(x *str.Buf) (const *str.Buf,int): pack(x)", "wrap(&a)"),
        ("named", "pack(x,y const *str.Buf) (const *str.Buf,const *str.Buf): (y,x)", "pack(y=&a,x=&b)"),
    ):
        for owner in "ab":
            binding = f" p,_={call}"
            code = f"""import std/str
{helper}
run() uint uses alloc:
 use a=str.buf_from("first")
 use b=str.buf_from("second")
{binding}
 s=p.as_str()
 {owner}.push("more")
 s.len
"""
            end = len(code.splitlines())
            error = ("E130", end, 2, end - 3, binding.index("&a") + 1, end - 1, 2)
            yield f"const_pointer_{name}_{owner}", code, [error] if owner == "a" else []

    for name, call, sources in (
        ("named", "pair(b=b.as_str(),a=a.as_str())", ("a", "b")),
        ("generic", "flip(a.as_str(),b.as_str())", ("b", "a")),
        ("repeated", "twice(a.as_str(),b.as_str())", ("a", "a")),
        ("static", "fixed(a.as_str())", ("a", "")),
        ("scalar", "first(a.as_str(),1)", ("a",)),
    ):
        for index, origins in enumerate(sources):
            unpack = "v,_" if index == 0 else "_,v"
            for owner in "ab":
                binding = f" {unpack}={call}"
                code = SOURCE + binding + f'\n {owner}.push("more")\n v.len\n'
                line = len(code.splitlines())
                expected = []
                if owner in origins:
                    col = binding.index(f"{owner}.as_str()") + 1
                    expected.append(("E130", line, 2, line - 2, col, line - 1, 2))
                yield f"{name}_{index}_{owner}", code, expected
    # The sibling of a converted pointer remains usable through its named owner.
    yield "named_active_pointer", """import std/str
struct W: sm *str.Buf, lines const *uint
W.close(): _=*lines
pack(sm *str.Buf,lines const *uint) W: W{sm,lines}
touch(i uint,w *W) uses alloc: if i==0: w.sm.push("!")
probe(sm *str.Buf) uint uses alloc:
 marker=1 as uint
 w=pack(sm,&marker)
 touch(0,&w)
 n=w.sm.as_str().len
 w.close()
 n
""", []

    for label, helper in (
        ("arg", "pack(s *str.Buf,p const *uint) (W,int): (W{s,p},1)"),
        ("field", "pack(s *str.Buf,p *uint) (W,int): (W{s,p},1)"),
        ("copy", "pack(s *str.Buf,p *uint) (W,int):\n q=p\n (W{s,q},1)"),
        ("forward", "make(s *str.Buf,p const *uint) W: W{s,p}\npack(s *str.Buf,p *uint) (W,int): (make(s,p),1)"),
    ):
        yield "named_in_tuple_" + label, f"""import std/str
struct W: sm *str.Buf, lines const *uint
{helper}
touch(i uint,w *W) uses alloc: if i==0: w.sm.push("!")
probe(sm *str.Buf) uint uses alloc:
 marker=1 as uint
 w,_=pack(sm,&marker)
 touch(0,&w)
 w.sm.as_str().len
""", []

    for owner in "ab":
        code = f"""import std/str
pack(x *str.Buf) ((const *str.Buf,int),int):
 q=x
 ((q,1),2)
run() uint uses alloc:
 use a=str.buf_from("first")
 use b=str.buf_from("second")
 t,_=pack(&a)
 p,_=t
 s=p.as_str()
 {owner}.push("more")
 s.len
"""
        yield "nested_tuple_" + owner, code, [("E130", 12, 2, 8, 11, 11, 2)] if owner == "a" else []

    yield "scalar_only", SOURCE + ' t=first(a.as_str(),1)\n _,n=t\n a.push("more")\n n\n', []

    for name, ty, view, effect in (
        ("slice", "[]uint", "[..]", ""),
        ("bytes", "bytes", ".as_str()", " uses alloc,mem"),
    ):
        setup = " a=[1,2]\n b=[3,4]\n c=[5,6]\n"
        header = f"pair(x,y {ty}) ({ty},{ty}): (x,y)\n"
        args = "flag bool"
        if ty == "bytes":
            header = "import std/str\n" + header
            args = "a,b,c *str.Buf,flag bool"
            setup = ""
        header += f"probe({args}) uint{effect}:\n" + setup
        a, b, c = (f"bytes({x}{view})" if ty == "bytes" else x + view for x in "abc")
        header += f" saved={a}\n if flag: saved={c}\n"
        for unpack, sources in (("v,_", "ac"), ("_,v", "b")):
            prefix = header + f" {unpack}=pair(saved,{b})\n"
            for owner in "abc":
                mutation = f'{owner}.push("more")' if ty == "bytes" else f"{owner}[0]=0"
                code = prefix + f" {mutation}\n v.len\n"
                lines = code.splitlines()
                expected = []
                if owner in sources:
                    at, col = next((i, s.index(owner + view) + 1) for i, s in enumerate(lines, 1) if owner + view in s)
                    expected.append(("E130", len(lines), 2, at, col, len(lines) - 1, 2))
                yield f"{name}_{unpack.index('v')}_{owner}", code, expected

    yield from forward_inline()


def forward_inline():
    # Pass a local copy in a different argument order from the declaration.
    swap = "Pair{low=r.pair.high high=r.pair.low}"
    join = "if r.pair.high.len>0: r.pair else: " + swap
    for tag, init, low in (("swap", swap, {"second"}), ("join", join, {"first", "second"})):
        code = """struct Pair: low,high const []byte
struct Row: pair Pair
merge(a,b Pair) Pair: Pair{low=b.low high=a.low}
outer(r Row) Pair:
 tmp=""" + init + """
 merge(b=tmp,a=r.pair)
check_value() uint:
 first byte[3]=[1,2,3]
 second byte[3]=[4,5,6]
 row=Row{pair=Pair{low=first[..] high=second[..]}}
 result=outer(row)
"""
        for field, origins in (("low", low), ("high", {"first"})):
            for owner, col in (("first", 24), ("second", 39)):
                source = code + f" chosen=result.{field}\n {owner}[0]=0\n return chosen.len\nmain() int: 0\n"
                expected = [("E130", 14, 9, 10, col, 13, 2)] if owner in origins else []
                yield f"forward_{tag}_{field}_{owner}", source, expected

    # The local and result fill the map. Selecting the first field must
    # still work without reserving space for a third copy.
    fields = [f"v{i}" for i in range(32)]
    values = " ".join(k + ("=first[..]" if i == 0 else "=second[..]") for i, k in enumerate(fields))
    wide = f"""struct Wide: {",".join(fields)} const []byte
copy_record(p Wide) Wide: p
outer(p Wide) Wide:
 tmp=p
 copy_record(tmp)
check_value() uint:
 first byte[3]=[1,2,3]
 second byte[3]=[4,5,6]
 row=Wide{{{values}}}
 result=outer(row)
 chosen=result.v0
"""
    for owner in ("first", "second"):
        source = wide + f" {owner}[0]=0\n return chosen.len\nmain() int: 0\n"
        expected = [("E130", 13, 9, 9, 14, 12, 2)] if owner == "first" else []
        yield f"forward_wide_{owner}", source, expected


def sites(binary, path):
    result = subprocess.run(
        [binary, "check", "--json", "--no-cache", "--safety-cfg-cutover", path.name],
        cwd=path.parent, env=dict(os.environ, QQ_STD=str(Path(__file__).resolve().parents[1] / "std")),
        capture_output=True, text=True, timeout=30,
    )
    data = json.loads(result.stdout)
    rows = check_report(data, result.returncode, require_solver_work=True)
    check_fixture_paths(rows, path, path.parent)
    if not data["safety_cfg_cutover"]["frontend_ok"]:
        raise ValueError((path.name, rows))
    return [(r["code"], r["line"], r["col"], r["binding"]["line"], r["binding"]["col"],
             r["mutation"]["line"], r["mutation"]["col"]) for r in rows]


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_tuple_returns_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            entry = Path(folder) / f"{name}.qq"
            entry.write_text(code, encoding="utf-8")
            actual = [sites(binary, entry) for binary in binaries]
            if all(report == expected for report in actual):
                passed += 1
            else:
                print("FAIL", name, actual, "expected", expected)
    print(f"Tuple return fields passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
