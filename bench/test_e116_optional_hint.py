#!/usr/bin/env python3
"""Check the optional payload repair at type mismatches."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HINT = " (use '??' for a fallback or bind the value with 'if value = opt:')"
OPTIONAL = "maybe() ?uint: none\n"
TAKE = "take(x uint) uint: x\n"
REF_HINT = " (import 'std/opt' and bind the pointer with 'if value = opt.as_ref(p):', then use 'value')"
MUT_HINT = " (import 'std/opt' and bind the pointer with 'if value = opt.as_mut(p):', then use 'value')"
CONST_HINT = " (start with a mutable optional pointer 'q'. Import 'std/opt' and bind the payload pointer with 'if value = opt.as_mut(q):')"
ITEM = "struct Item: n uint\n"
READ = ITEM + "read(p const *Item) uint: p.n\n"
EDIT = ITEM + "edit(p *Item): p.n+=1\n"
CASES = (
    (OPTIONAL + TAKE + "main() uint: take(@maybe())\n", "uint", "?uint", HINT, (1, "take")),
    ("maybe() ?byte: none\npick<T>(x T,n uint) T: x\nmain() byte: pick<byte>(n=2,x=@maybe())\n",
     "byte", "?byte", HINT, (2, "pick")),
    (OPTIONAL + "main() uint:\n return @maybe()\n", "uint", "?uint", HINT),
    (OPTIONAL + "main() uint:\n @x uint=maybe()\n x\n", "uint", "?uint", HINT),
    ("read(x ?word) uint: @x\n", "uint", "?word", HINT),
    ("read(x ?uint) byte: @x\n", "byte", "?uint", ""),
    ("read(x ?str) uint: @x\n", "uint", "?str", ""),
    ("read(x ?str) ?uint: @x\n", "?uint", "?str", ""),
    (READ + "probe(p *?Item) uint: read(@p)\n", "const *Item", "*?Item", REF_HINT, (1, "read")),
    (READ + "probe(p const *?Item) uint: read(@p)\n", "const *Item", "const *?Item", REF_HINT, (1, "read")),
    (EDIT + "probe(p *?Item): edit(@p)\n", "*Item", "*?Item", MUT_HINT, (1, "edit")),
    (EDIT + "probe(p const *?Item): edit(@p)\n", "*Item", "const *?Item", CONST_HINT, (1, "edit")),
    (READ + "struct Other: n uint\nprobe(p *?Other) uint: read(@p)\n", "const *Item", "*?Other", "", (1, "read")),
    ("read(p const *uint) uint: *p\nprobe(p ?*uint) uint: read(@p)\n", "const *uint", "?*uint", HINT, (1, "read")),
    ("read(p const *?byte) ?byte: *p\nprobe(p *? ?byte) ?byte: read(@p)\n",
     "const *?byte", "*? ?byte", REF_HINT, (1, "read")),
    ("read(p const *byte) byte: *p\nprobe(p *? ?byte) byte: read(@p)\n",
     "const *byte", "*? ?byte", "", (1, "read")),
    (ITEM + "provide(p *?Item) const *Item: @p\n", "const *Item", "*?Item", REF_HINT),
)
REPAIRS = """maybe(present bool) ?word:
 if present: return 4
 none
take(x uint) uint: x
fallback(present bool) uint: take(maybe(present) ?? 8)
checked(present bool) uint:
 if x=maybe(present): return take(x)
 8
read(opt ?const *uint) uint: if p = opt: *p else: 0

main() int uses panic:
 x uint=42
 assert(read(&x)==42 && read(none)==0)
 assert(fallback(true)==4 && fallback(false)==8)
 assert(checked(true)==4 && checked(false)==8)
 0
"""

POINTER_REPAIRS = """import std/opt
import std/str
mut drops=0
struct Item: text str.Buf
Item.close() uses alloc state:
 drops++
 text.close()
read(p const *Item) uint: p.text.len
edit(p *Item) uses alloc: p.text.push("!")
read_optional(p const *?Item) uint:
 if value=opt.as_ref(p): return read(value)
 0
edit_optional(p *?Item) uses alloc:
 if value=opt.as_mut(p): edit(value)
main() uses alloc state panic:
 if true:
  slot ?Item=Item{str.buf_from("abc")}
  edit_optional(&slot)
  assert(read_optional(&slot)==4)
  assert(drops==0)
 assert(drops==1)
 absent ?Item=none
 edit_optional(&absent)
 assert(read_optional(&absent)==0)
 assert(drops==1)
"""


def check(tool, work):
    source = work / "main.qq"
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", QQ_CACHE=str(work / "cache"))

    def run(*flags):
        return subprocess.run([tool, *flags, source.name], cwd=work, env=settings,
                              capture_output=True, text=True, timeout=20)

    for marked, want, got, hint, *callee in CASES:
        offset = marked.index("@")
        line = marked.count("\n", 0, offset) + 1
        column = offset - marked.rfind("\n", 0, offset)
        source.write_text(marked.replace("@", ""))
        prefix = f"argument {callee[0][0]} of '{callee[0][1]}' expects" if callee else "type mismatch: expected"
        for flags in ((), ("--freestanding",)):
            result = run("check", "--json", *flags)
            report = json.loads(result.stdout)
            advice = "" if flags and hint in (REF_HINT, MUT_HINT, CONST_HINT) else hint
            message = f"{prefix} '{want}', got '{got}'" + advice
            rows = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in report["errors"]]
            if result.returncode != 1 or report["ok"] is not False:
                raise AssertionError((tool, result))
            expected = [("E116", source.name, line, column, message)]
            if rows != expected:
                raise AssertionError((tool, flags, marked, expected, rows))
    source.write_text(
        "read(x ?const *uint) uint: *x ?? 0\nwrite(x ?*uint): *x=1\n"
        "plain(x ?uint) uint: *x\nnothing(x ?*void): _=*x\n"
        "probe(x ?**Missing): _=*x\n"
    )
    result = run("check", "--json")
    hint = ". Bind it with 'if p = opt:' before using '*p'"
    expected = [
        ("E102", 5, 7, "unknown type 'Missing'"),
        ("E116", 1, 28, "cannot dereference optional pointer '?const *uint'" + hint),
        ("E116", 2, 18, "cannot dereference optional pointer '?*uint'" + hint),
        ("E116", 3, 22, "cannot dereference non-pointer type '?uint'"),
        ("E116", 4, 22, "cannot dereference non-pointer type '?*void'"),
        ("E116", 5, 24, "cannot dereference non-pointer type '?**<err>'"),
    ]
    rows = [(e["code"], e["line"], e["col"], e["msg"]) for e in json.loads(result.stdout)["errors"]]
    if result.returncode != 1 or rows != expected:
        raise AssertionError((tool, result))
    for program in (REPAIRS, POINTER_REPAIRS):
        source.write_text(program)
        result = run("run", "-t", "native")
        if result.returncode or result.stdout or result.stderr:
            raise AssertionError((tool, result))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-optional-hint-") as tmp:
        for tool in (args.qqc, args.qq):
            check(tool.resolve(), Path(tmp))
    print("PASS optional value and optional pointer hints and repairs in both compilers")
