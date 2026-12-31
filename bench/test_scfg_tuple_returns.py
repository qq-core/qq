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


def cases():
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
