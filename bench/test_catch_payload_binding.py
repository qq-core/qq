#!/usr/bin/env python3
"""Check payload binding recovery without changing ordinary fallback expressions."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HEAD = "read() uint!bad((uint,uint))|other((uint,uint)): fail bad((2,3))\n"
ONE = "bind the payload to one name (unpack a tuple in the handler body)"
EMPTY = "omit '()' to ignore the payload, or write '(name)' to bind it"
INFERRED = "the payload binding type is inferred. Write '(name)' without a type"

INVALID = (
    ("missing_tag", "struct Fallback: value uint\nFallback.get() uint: value\nfield(s Fallback) uint: read() catch @{ s.get() }\n",
     ("a braced catch needs an error tag. Use 'catch { _: ... }' to handle every error",)),
    ("inline_block", "f() uint!other((uint,uint)):\n v = read() @!bad(pair) { return pair.0 }\n v\n",
     ("unexpected '!' in statement (write '!tag(name): { ... }' for a payload handler)",)),
    ("inline_wildcard", "f() uint:\n v = read() @!bad(_) { return 0 }\n v\n",
     ("unexpected '!' in statement",)),
    ("inline_extra", "f() uint!other((uint,uint)) { read() !bad(a@,b): a+b }\n", (ONE,)),
    ("inline_empty", "f() uint!other((uint,uint)) { read() !bad@(): 0 }\n", (EMPTY,)),
    ("inline_tuple", "f() uint!other((uint,uint)) { read() !bad(@(a,b)): a+b }\n", (ONE,)),
    ("framed_extra", "f() uint: read() catch {bad(a@,b): a+b, other(p): p.0}\n", (ONE,)),
    ("framed_group", "f() uint: read() catch {bad(p)|other(a@,b): 0}\n", (ONE,)),
    ("grouped_wildcard", "f() uint: read() catch {bad(p)|@_: 0}\n",
     ("wildcard '_' must stand alone in a catch arm",)),
    ("framed_type", "f() uint: read() catch {bad(p@: (uint,uint)): 0, other(q): q.0}\n", (INFERRED,)),
    ("framed_array", "f() uint: read() catch {bad(@[a,b]): 0, other(q): q.0}\n", (ONE,)),
    ("indented_type", "f() uint:\n read() catch:\n  bad(p)|other(q@: []uint): 0\n", (INFERRED,)),
    ("indented_sibling", "f() uint:\n read() catch:\n  bad@(): 0\n  other(@(a,b)): a+b\n", (EMPTY, ONE)),
    ("interpolation", 'f() uses alloc: _=f"{read() !bad(a@,b):a}()"\n', (ONE,)),
)

VALID = """f() uint: read() catch {bad(p)|other(p): p.0+p.1}
g() uint: read() !bad(p): p.0 !other(p): p.1
h() uint: read() catch {bad: 0, other(p): p.1}
struct Fallback: value uint
Fallback.get() uint: value
field(s Fallback) uint: read() catch { _: s.get() }
"""

SCHEMA = "type Read=wide(byte)|bad(uint)|missing\nread() uint!Read: fail bad(41)\n"
OPEN = "opaque() uint!: 7\n"
GROUP = "read() uint!one(uint)|two(uint)|three(uint): fail one(4)\n"
IGNORE_GROUP = "bind the same name on every tag or omit all payload bindings in this arm"
PAYLOAD_TYPES = (
    (GROUP + "f() uint: read() catch {one(n)|@two(m)|three(n): n}\n",
     "every grouped tag must bind the same payload name"),
    (GROUP + "f() uint: read() catch {one(n)|two(@_)|three(n): n}\n", IGNORE_GROUP),
    (GROUP + "f() uint: read() catch {one(@_)|two(n)|three(n): n}\n", IGNORE_GROUP),
    (GROUP + "f() uint: read() catch {one(@_) as tag: 0, _: 1}\n",
     "omit '(_)' after the error tag to ignore its payload"),
    (GROUP + "f() uint: read() catch {one(n)|two(n) as @tag: n, _: 1}\n",
     "choose a payload binding or an 'as' tag binding"),
    (SCHEMA + "f() uint: read() !bad(@_): 1 !missing: 0 !wide: 2\n",
     "omit '(_)' after the error tag to ignore its payload"),
    (SCHEMA + "f() uint: read() catch {_(@p): 0}\n",
     "write '_' without parentheses in a catch-all arm"),
    (SCHEMA + "f() uint: @read() catch {bda(n): n, _: 0}\n",
     "error tag 'bda' is not raised by this expression. Available tags are 'bad|missing|wide'"),
    (SCHEMA + "f() uint: @read() catch {bad: 0, bda(n): n, _: 0}\n",
     "error tag 'bda' is not raised by this expression. Available tags are 'missing|wide'"),
    (SCHEMA + "f() uint: @read() catch {bad: 0, bad(n): n, _: 0}\n",
     "error tag 'bad' was already handled by an earlier arm"),
    (SCHEMA + "f() uint: @read() catch {missing(n): n, _: 0}\n",
     "error tag 'missing' carries no payload. Remove the payload binding"),
    (SCHEMA + "f() uint: @read() catch {bad(n)|missing(n): n, _: 0}\n",
     "error tag 'missing' carries no payload. Give this tag a separate arm without a payload binding"),
    (SCHEMA + "f() uint: @read() !bad(n)|wide(n): n !_: 0\n",
     "'bad(uint)' and 'wide(byte)' have different payload types. Give them separate catch arms"),
    (OPEN + "f() uint: @opaque() catch {other: 0, bad(n): n, _: 0}\n",
     "cannot bind a payload for 'bad' without a known payload type"),
    (OPEN + "f() uint: @opaque() catch {bad as name: name.len, bad(n): n, _: 0}\n",
     "error tag 'bad' was already handled by an earlier arm"),
    (OPEN + "f() uint: @opaque() catch {_: 0, bad(n): n}\n",
     "error tag 'bad' was already handled by an earlier arm"),
    ("import left\nimport right\nread() uint!bad(left.Code)|wide(right.Code): fail bad(left.Code{41})\n"
     "f() uint: @read() catch {bad(n)|wide(n): n.value}\n",
     "'bad(left.Code)' and 'wide(right.Code)' have different payload types. Give them separate catch arms"),
)

FALLBACKS = """import std/str

type DiscardError = discarded(str.Buf)
discardable() uint!DiscardError uses alloc: fail discarded(str.buf_from("ignored"))

flag(ok bool) bool!bad:
 if !ok: fail bad
 true
value(ok bool) uint!bad:
 if !ok: fail bad
 18
pred(a,b uint) bool: a>b
fallback(a,b uint) uint: a+b
select(ok bool,a,b uint) uint:
 if flag(ok) catch pred(a,b): return 7
 3
choose(n uint,yes bool) uint: if yes: n else: 0
struct Row: n uint
positive(n uint) bool: n>0
pick(n uint,yes bool,row Row) uint: if yes: row.n else: n
before() uint: 7 !after(a) { if a==0: fail bad }
first() uint: 7 !next(a,b): a>b else fail bad
first_if(flag bool) uint: return if flag: 7 else: 8 !next_if(a,b): a>b else fail bad
first_trust() uint: return trust: 7 !next_trust(a,b): a>b else fail bad
bare() uint!missing: fail missing
main() uses alloc:
 assert((discardable() !discarded: 9)==9)
 n=discardable() !discarded(msg): { msg.len }
 assert(n==7 && pick(1 !positive(n) {3})==1 && before()==7)
 after(n) !bad: { assert(false) }
 assert(select(true,1,2)==7)
 assert(select(false,3,2)==7)
 assert(select(false,1,2)==3)
 assert(choose(7 !pred(1,2))==7)
 assert(choose(7 !pred(2,1))==0)
 assert(first()==7 && first_if(false)==8 && first_trust()==7)
 assert((bare() catch {missing as name: name.len})==7)
 failed=0
 next(0,1) catch {bad: failed+=1}
 next_if(0,1) catch {bad: failed+=2}
 next_trust(0,1) catch {bad: failed+=4}
 assert(failed==7)
 use s=f"{value(false) catch fallback(10,5):04x}"
 use t=f"{choose(7 !pred(1,2)):04x}"
 assert(s.as_str()=="000f" && t.as_str()=="0007")
"""


def locations(marked):
    for line, text in enumerate(marked.splitlines(), 1):
        col = 1
        for char in text:
            if char == "@":
                yield line, col
            else:
                col += len(char.encode("utf-8"))


def check(exe, directory):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(source, *flags):
        return subprocess.run(
            [exe, *flags, source.name], cwd=directory, env=settings,
            capture_output=True, text=True, timeout=20,
        )

    for name, tail, messages in INVALID:
        source = directory / f"{name}.qq"
        marked = HEAD + tail
        source.write_text(marked.replace("@", ""), encoding="utf-8")
        result = run(source, "check", "--json", "--no-cache")
        report = json.loads(result.stdout)
        expected = [("E010", source.name, line, col, msg) for (line, col), msg in
                    zip(locations(marked), messages, strict=True)]
        errors = [(d["code"], d["file"], d["line"], d["col"], d["msg"]) for d in report.get("errors", ())]
        if result.returncode != 1 or errors != expected:
            raise AssertionError((exe, name, result, errors, expected))

    for name in ("left", "right"):
        (directory / f"{name}.qq").write_text("struct Code: value uint\n", encoding="utf-8")
    source = directory / "payload_types.qq"
    for marked, message in PAYLOAD_TYPES:
        source.write_text(marked.replace("@", ""), encoding="utf-8")
        result = run(source, "check", "--json", "--no-cache")
        line, col = next(locations(marked))
        errors = json.loads(result.stdout).get("errors", ())
        actual = [(d["code"], d["file"], d["line"], d["col"], d["msg"]) for d in errors]
        expected = [("E116", source.name, line, col, message)]
        if result.returncode != 1 or actual != expected:
            raise AssertionError((exe, marked, result, expected))

    source = directory / "valid.qq"
    source.write_text(HEAD + VALID + SCHEMA.replace("read()", "read_mixed()")
                      + "mixed() uint: read_mixed() catch {bad(n): n, missing: 0, wide(n): n as uint}\n",
                      encoding="utf-8")
    result = run(source, "check", "--json", "--no-cache")
    if result.returncode != 0 or not json.loads(result.stdout)["ok"]:
        raise AssertionError((exe, result))

    source = directory / "fallbacks.qq"
    source.write_text(FALLBACKS, encoding="utf-8")
    result = run(source, "run", "-t", "interp")
    if result.returncode != 0 or result.stdout or result.stderr:
        raise AssertionError((exe, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-catch-binding-") as raw:
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            check(exe, Path(raw))
    print("PASS catch payload diagnostics and ordinary fallback controls in both compilers")


if __name__ == "__main__":
    main()
