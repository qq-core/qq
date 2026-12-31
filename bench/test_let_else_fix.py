#!/usr/bin/env python3
"""Keep optional binding recovery from changing which variable gets written."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SHADOW = b"""pick(o ?uint) uint:
 x=9
 if true:
  let x=o @else return 0
  _=x
 x
main() uint: pick(3)
"""
MESSAGE = "optional 'let' bindings require 'else:' or 'else { ... }'"
SPELLING = "write 'let name = value else: ...' or 'let name = value else { ... }' for an optional binding"
TUPLE = """mut trace=0
struct Mark: digit uint
Mark.close() uses state: trace=trace*10+digit

pair(ready bool) ?(uint,uint) uses state:
 trace+=1
 if ready: (2,3) else: none

shadow(ready bool) uint uses state:
 x=20
 if true:
  let x,y=pair(ready) else: return x+1
  if x*y!=6: return 0
 x

positions(p ?(uint,uint,uint)) uint:
 let a,_,c=p else:
  return 17
 a+c

repeated(p ?(uint,uint)) uint:
 let value,value=p else: return 19
 value

loop() uint:
 total=0
 for i..3:
  let a,b=if i>0: (i,i) else: none else: continue
  total+=a+b
 total

marks(ready bool) ?(Mark,Mark):
 if !ready: return none
 (Mark{2},Mark{3})

owning(ready bool) uint uses state:
 let keep,_=marks(ready) else { return 0 }
 keep.digit

main() uses panic state:
 assert(shadow(true)==20 && shadow(false)==21 && trace==2)
 assert(positions((3,2,4))==7 && positions(none)==17)
 assert(repeated((2,3))==3 && repeated(none)==19)
 assert(loop()==6)
 trace=0
 assert(owning(false)==0 && trace==0)
 assert(owning(true)==2 && trace==32)
"""


def invoke(exe, path, *args):
    return subprocess.run(
        [str(exe), *args, path.name], cwd=path.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True, timeout=25, check=False,
    )


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check(exe, path, status, *flags):
    result = invoke(exe, path, "check", "--json", *flags)
    require((result.returncode, result.stderr) == (status, b""), (exe, flags, result))
    row = json.loads(result.stdout)
    require(row["ok"] is (status == 0), row)
    return row


def check_no_fix(exe, path, source, message=MESSAGE):
    parts = source.split(b"@")
    raw = b"".join(parts)
    path.write_bytes(raw)
    expected = []
    before = b""
    for part in parts[:-1]:
        before += part
        line, col = 1 + before.count(b"\n"), len(before.rsplit(b"\n", 1)[-1]) + 1
        expected.append(("E010", line, col, message))
    for flags in ((), ("--fix", "--dry-run"), ("--fix",), ("--fix", "--atomic")):
        row = check(exe, path, 1, *flags)
        errors = [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
        require(errors == expected, row)
        require(all("fix" not in e for e in row["errors"]), row)
        require(not row.get("edits") and path.read_bytes() == raw, row)


def check_binding_prefixes(exe, path):
    for binding in (
        b"@let mut x=o else return 0",
        b"@let x:=o else: return 0",
        b"@mut x=o else { return 0 }",
        b"@mut x:=o else:\n   return 0",
        b"@let mut x=if true: o else: none else: return 0",
        b"@let mut x=\n   o else: return 0",
    ):
        check_no_fix(exe, path, SHADOW.replace(b"let x=o @else return 0", binding), SPELLING)
    for source in (
        b"f(p ?(uint,uint)) uint { @let a,b:=p else: return 0; a+b }\n",
        b"f(p ?(uint,uint)) uint:\n @mut a,b=\n  p else { return 0 }\n a+b\n",
        b"f(o ?uint) uint { @let x:=\n o else { let y=0; return y }; x }\n",
    ):
        check_no_fix(exe, path, source, SPELLING)

    # A misplaced fallback must not turn a shadow binding into an assignment.
    split = "put 'else' on the same line as the value, as in 'let x = value else: return'"
    for binding in (
        b"let x=o\n  @else: return 0",
        b"let x=\n   o\n  @else { let y=0; return y }",
        b"let x=o // absent\n   @else:\n    return 0",
    ):
        check_no_fix(exe, path, SHADOW.replace(b"let x=o @else return 0", binding), split)
    check_no_fix(exe, path, b"f(p ?(uint,uint)) uint { let a,b=p\n@else { return 0 }\n a+b }\n", split)

    check_no_fix(exe, path, b"f(o ?uint):\n if true: @let x=o\n else: return\n",
                 "ordinary locals do not use 'let' or 'mut'. Write 'x = ...'")

    # The last arm owns the guard. Deleting the prefix could write the outer x.
    nested = "write 'x = ...' for a local or 'let x = (value) else: ...' for an optional binding"
    for binding in (
        b"@let x=if false: 6 else: o else return 8",
        b"@mut x=\n   if false: 6 else: o else { return 8 }",
    ):
        check_no_fix(exe, path, SHADOW.replace(b"let x=o @else return 0", binding), nested)

    # Recovery ends at the fallback. Only the following local can be repaired.
    source = b"f(o ?uint) uint { let mut x=o else { let z=0; return z }; let y=4; y }\n"
    path.write_bytes(source)
    row = check(exe, path, 1, "--fix", "--dry-run")
    edit, = row["edits"]
    lo, hi = edit["p"]
    require(lo == source.index(b"let y=") and source[lo:hi] == b"let " and edit["s"] == "", row)
    require(len(row["errors"]) == 2 and row["errors"][0]["msg"] == SPELLING, row)
    require(path.read_bytes() == source, row)

    # An initializer's own else does not turn an ordinary local into a guard.
    for source, old in (
        (b"f(b bool) uint { let x=if b: 3 else: 9; x }\n", b"let "),
        (b"f(b bool) uint { let mut x=if b: 3 else: 9; x }\n", b"let mut "),
        (b"f(b bool) uint { let x=if b { 3 } else { 9 }; x }\n", b"let "),
        (b"f(b bool) uint:\n mut x=\n  if b: 3 else: 9\n x\n", b"mut "),
        (SHADOW.replace(b"let x=o @else", b"let mut x uint=o else:"), b"let mut "),
    ):
        path.write_bytes(source)
        edit, = check(exe, path, 1, "--fix", "--dry-run")["edits"]
        lo, hi = edit["p"]
        require(source[lo:hi] == old and edit["s"] == "", edit)


def check_depth_limit(exe, path):
    prefix = b"pick(o ?uint) uint { let x=o @else return "
    suffix = b"; x }\nother(o ?uint) uint { let z=o @else return 1; z }\n"
    check_no_fix(exe, path, prefix + b"(" * 168 + b"0" + b")" * 168 + suffix)
    raw = (prefix + b"(" * 169 + b"0" + b")" * 169 + suffix).replace(b"@", b"")
    path.write_bytes(raw)
    row = check(exe, path, 1, "--fix")
    errors = row["errors"]
    positions = [(e["code"], e["line"], e["col"]) for e in errors]
    require(positions == [("E010", 1, 30), ("E020", 1, 211)], row)
    require(errors[0]["msg"] == MESSAGE, row)
    require(all("fix" not in e for e in errors) and not row.get("edits"), row)
    require(path.read_bytes() == raw, (exe, path))


def check_guard_exit(exe, path):
    start = "pick(p ?(uint,uint),bail bool) uint:\n let a,b=p else:"
    for body, pos in ((" (10,20)", (2, 18)), ("\n  if bail: return 7\n  (10,20)", (3, 3))):
        source = (start + body + "\n a+b\n").encode()
        path.write_bytes(source)
        for flags in ((), ("--safety-cfg-cutover",)):
            row = check(exe, path, 1, *flags)
            error, = row["errors"]
            require((error["code"], error["line"], error["col"]) == ("E018", *pos), (exe, row))
            require(error["msg"] == "the 'else' block of a 'let' binding must exit", (exe, row))
            require("fix" not in error and not row.get("edits") and path.read_bytes() == source, (exe, row))
    path.write_text(start + "\n  if bail: return 7\n  else: return 9\n a+b\n", encoding="utf-8")
    check(exe, path, 0)
    check(exe, path, 0, "--safety-cfg-cutover")


def check_guard_views(exe, path):
    common = (
        'let fallback,b=p else: return fallback()',
        "let text,b=p else: return text.index_of_byte(\"xy\",'y') ?? 0",
        'let self,b=p else: return self.value',
        'let fallback=p else: return fallback()',
    )
    go_only = (
        'let a,b=p else: return nil',
        'let x,y=p else: return 1',
        'let nil,b=p else: return 2',
        'let Word,b=p else: return 3',
    )
    source = f"""import std/str as text
fallback() uint: 19
func_shadow(p ?(uint,uint)) uint:
 {common[0]}
 fallback+b
module_shadow(p ?(uint,uint)) uint:
 {common[1]}
 text+b
struct Counter: value uint
Counter.recv_shadow(p ?(uint,uint)) uint:
 {common[2]}
 self+b
scalar_shadow(p ?uint) uint:
 {common[3]}
 fallback
nil_param(p ?(uint,uint),nil uint) uint:
 {go_only[0]}
 a+b
nil_type<nil>(p ?(uint,uint),other nil) uint:
 {go_only[1]}
 x+y
nil_target(p ?(uint,uint)) uint:
 {go_only[2]}
 nil+b
type_target<Word>(p ?(uint,uint),w Word) uint:
 {go_only[3]}
 Word+b
separate(p ?(uint,uint)) uint:
 let first,last=p else: return 0
 first+last
"""
    path.write_text(source, encoding="utf-8")
    check(exe, path, 0)
    for style, binding in (("python", b"first, last ="), ("js", b"const [first, last] ="),
                           ("go", b"first, last :=")):
        result = invoke(exe, path, "view", "--style", style)
        require((result.returncode, result.stderr) == (0, b""), (style, result))
        for guard in common:
            require(guard.encode() in result.stdout, (style, guard, result))
        for guard in go_only:
            require((guard.encode() in result.stdout) == (style == "go"), (style, guard, result))
        require(binding in result.stdout, (style, result))


def check_tuple_bindings(exe, path, views):
    path.write_text(TUPLE, encoding="utf-8")
    check(exe, path, 0)
    check(exe, path, 0, "--safety-cfg-cutover")
    result = invoke(exe, path, "run", "-t", "interp")
    require((result.returncode, result.stdout, result.stderr) == (0, b"", b""), (exe, result))
    if views:
        for style, binding in (("python", b"a, _, c ="), ("js", b"const [a, , c] ="), ("go", b"a, _, c :=")):
            result = invoke(exe, path, "view", "--style", style)
            require((result.returncode, result.stderr) == (0, b""), (style, result))
            require(b"let x,y=pair(ready) else: return x+1" in result.stdout, (style, result))
            require(binding in result.stdout, (style, result))
            repeated = b"value, value =" if style == "python" else b"let value,value=p else: return 19"
            require(repeated in result.stdout, (style, result))

    check_guard_exit(exe, path)
    # Iteration introduces new targets through an ordinary unpack in the checker.
    path.write_text("""struct Pairs: first uint
Pairs.next() ?(uint,uint): (first,3)
read() uint:
 for left,right in Pairs{2}:
  return left*right
 0
main() uint: read()
""", encoding="utf-8")
    check(exe, path, 0)
    check(exe, path, 0, "--safety-cfg-cutover")
    result = invoke(exe, path, "run", "-t", "interp")
    require((result.returncode, result.stdout, result.stderr) == (6, b"", b""), (exe, result))
    if views:
        check_guard_views(exe, path)
    check_no_fix(exe, path, b"f(p ?(uint,uint)) uint { let a,b=p @else return 0; a+b }\n")
    invalid = (
        ("?(uint,uint,uint)", "let a,b=p else: return 0", "E116", "tuple has 3 values but 2 bindings"),
        ("(uint,uint)", "let a,b=p else: return 0", "E116", "binding with 'else' requires an optional"),
        ("(uint,uint)", "let a,b=p", "E010", "ordinary locals do not use 'let' or 'mut'"),
    )
    for ty, binding, code, message in invalid:
        raw = f"f(p {ty}) uint:\n {binding}\n 1\n".encode()
        path.write_bytes(raw)
        row = check(exe, path, 1, "--fix")
        error, = row["errors"]
        require(error["code"] == code and message in error["msg"], (exe, row))
        require("fix" not in error and not row.get("edits") and path.read_bytes() == raw, (exe, row))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-let-else-fix-") as raw:
        path = Path(raw) / "main.qq"
        for exe, views in ((args.qqc.resolve(), False), (args.qq.resolve(), True)):
            check_no_fix(exe, path, SHADOW)
            check_no_fix(exe, path, b"f(o ?uint) uint uses io { let x=o @else exit(7); x }\n")
            check_no_fix(exe, path, b"f(o ?uint,b bool) uint uses io:\n if b: let x=o @else exit(7)\n 1\n")
            check_no_fix(exe, path, b"f(o ?uint) uint!bad { let x=o @else bad(7); x }\n")
            check_no_fix(exe, path, b"f(o ?uint) uint { let x=o @else return 0 let y=o @else return 1; x+y }\n")
            indented = SHADOW.replace(b"@else return 0", b"@else\n   return 0")
            crlf = indented.replace(b"x=9", b"x=9\n // \xf0\x9f\x8c\xbf").replace(b"\n", b"\r\n")
            check_no_fix(exe, path, crlf)
            check_depth_limit(exe, path)
            check_tuple_bindings(exe, path, views)
            check_binding_prefixes(exe, path)
            wrapped = SHADOW.replace(b"x=o @else", b"x=\n   o @else")
            check_no_fix(exe, path, wrapped)
            fallible = b"""fetch(n uint,calls *uint) ?uint!bad:
 *calls+=1
 if n==0: fail bad
 if n==1: return none
 4
pick(n uint,calls *uint) uint!bad:
 x=17
 if true:
  let x=
   fetch(n,calls)? else: return x+1
  if x!=4: return 0
 x
main():
 calls=0
 assert((pick(0,&calls) !_: 19)==19&&calls==1)
 assert((pick(1,&calls) !_: 0)==18&&calls==2)
 assert((pick(2,&calls) !_: 0)==17&&calls==3)
"""
            inline_else = b"""pick(o ?uint,b bool) uint {
 x=9
 if b: let x=
  o else: return 6 else: x=4
 x
}
main() uint: if pick(3,true)==9 && pick(3,false)==4 && pick(none,true)==6: 0 else: 1
"""

            for source, status in (
                (SHADOW.replace(b"@else", b"else:"), 9),
                (SHADOW.replace(b"@else return 0", b"else { return 0 }"), 9),
                (SHADOW.replace(b"let x=o @else", b"x=o else"), 3),
                (wrapped.replace(b"@else", b"else:"), 9),
                (wrapped.replace(b"@else return 0", b"else:\n    return 0"), 9),
                (wrapped.replace(b"o @else return 0", b"(if true: o else: none) else { return 0 }"), 9),
                (fallible, 0),
                (inline_else, 0),
                (TUPLE.replace("x,y=pair(ready)", "x,y=\n   pair(ready)").encode(), 0),
            ):
                path.write_bytes(source)
                row = check(exe, path, 0)
                require(row == {"ok": True}, (exe, row))
                result = invoke(exe, path, "run", "-t", "interp")
                require((result.returncode, result.stdout, result.stderr) == (status, b"", b""), (exe, result))

    print("PASS optional binding diagnostics and edit safety in both compilers")


if __name__ == "__main__":
    main()
