#!/usr/bin/env python3
"""Check parser recovery and qualified error aliases in both compilers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

TUPLE = """_pair() (int,int):
 (1,2)
main() int:
 if a, b = _pair():
  return a + b
 0
"""


def require(condition, context):
    if not condition:
        raise AssertionError(context)


def tuple_binding_recovery(exe: Path, source: Path) -> None:
    prefix = "_pair() (uint, uint): (1, 2)\nmain():\n"
    suffix = " = _pair()\n _ = a + b\n"
    message = "write tuple bindings without parentheses, as in 'a, b = value'"
    for flags in ((), ("--safety-cfg-cutover",)):
        source.write_text(prefix + " (a, b)" + suffix, encoding="utf-8")
        rc, row = run(exe, source, *flags)
        require(rc == 1 and diagnostic_signature(row) == [("E010", 3, 2, message)], (exe, row))
        source.write_text(prefix + " a, b" + suffix, encoding="utf-8")
        rc, row = run(exe, source, *flags)
        require(rc == 0 and row["ok"], (exe, row))
        source.write_text("pair(a, b uint) (uint, uint):\n (a, b)\n", encoding="utf-8")
        rc, row = run(exe, source, *flags)
        require(rc == 0 and row["ok"], (exe, row))


def local_const_recovery(exe: Path, source: Path) -> None:
    text = """read() uint:
 const LIMIT uint = 10
 n = LIMIT
 p const *uint = &n
 *p
fast() uint { const WIDTH = 2; WIDTH }
fn f() int:
 const UNSET: int = -1
 return UNSET
"""
    message = "declare constants at module scope or write 'name Type = value' for a local binding"
    module = "const LIMIT uint = 10\nconst WIDTH = 2\nconst UNSET: int = -1\n"
    for flags in ((), ("--safety-cfg-cutover",)):
        source.write_text(text, encoding="utf-8")
        rc, row = run(exe, source, *flags)
        require(rc == 1 and diagnostic_signature(row) == [
            ("E010", 2, 2, message), ("E010", 6, 15, message), ("E010", 8, 2, message),
        ], (exe, row))
        require(all("fix" not in error for error in row["errors"]), (exe, row))
        local = text.replace("const LIMIT", "LIMIT").replace("const WIDTH =", "WIDTH uint =")
        global_ = module + text.replace(" const LIMIT uint = 10\n", "").replace("const WIDTH = 2; ", "")
        local = local.replace("const UNSET:", "UNSET")
        global_ = global_.replace(" const UNSET: int = -1\n", "")
        for repaired in (local, global_):
            source.write_text(repaired, encoding="utf-8")
            rc, fixed = run(exe, source, *flags)
            require(rc == 0 and fixed["ok"], (exe, repaired, fixed))
        collision = "mut n uint = 1\nread() uint:\n const n = 10\n n\n"
        source.write_text(collision, encoding="utf-8")
        rc, row = run(exe, source, *flags)
        require(rc == 1 and diagnostic_signature(row) == [("E010", 3, 2, message)], (exe, row))
        source.write_text(collision.replace("const n =", "n uint ="), encoding="utf-8")
        rc, fixed = run(exe, source, *flags)
        require(rc == 0 and fixed["ok"], (exe, fixed))


def typed_local_colon(exe: Path, source: Path) -> None:
    prefix = 'const LIMIT: uint = 10\nconst UNIT uint = 1\nconst TITLE = "β"\n'
    cases = (
        (prefix + "main():\n total:uint=0\n _=total+LIMIT+UNIT\n", "total:uint", " "),
        ("main() { bytes :byte[2]=[0, 1]; _=bytes[0] }\n", "bytes :byte", ""),
        ("struct Cell<T>: value T\nmain():\n c: Cell<uint>=Cell<uint>{7}\n _=c.value\n", "c: Cell", ""),
        (
            "struct Cell<T>: value T\nmain():\n c:Cell<Cell<uint>>=Cell<Cell<uint>>{Cell<uint>{7}}\n _=c.value\n",
            "c:Cell", " ",
        ),
        ("const N=2\nmain() { xs:byte[N * 2]=[1,2,3,4]; _=xs[3] }\n", "xs:byte", " "),
    )
    message = "omit ':' in a local, as in 'i uint = 2'. File constants can use 'const LIMIT uint = 8'"
    for flags in ((), ("--safety-cfg-cutover",)):
        for program, marker, replacement in cases:
            col_at = program.index(marker) + marker.index(":")
            line = 1 + program.count("\n", 0, col_at)
            col = col_at - program.rfind("\n", 0, col_at)
            start = len(program[:col_at].encode())
            source.write_text(program, encoding="utf-8")
            status, row = run(exe, source, *flags)
            if status != 1 or diagnostic_signature(row) != [("E010", line, col, message)]:
                raise AssertionError((exe, row))
            fix = row["errors"][0]["fix"]
            if fix != {"line": line, "p": [start, start + 1], "old": ":", "new": replacement}:
                raise AssertionError((exe, fix))
            raw = source.read_bytes()
            source.write_bytes(raw[:start] + fix["new"].encode() + raw[start + 1:])
            status, repaired = run(exe, source, *flags)
            if status or not repaired["ok"]:
                raise AssertionError((exe, program, repaired))

        unrepaired = (
            "main():\n total: uint\n",
            "main():\n bytes:byte[\n  2\n ]=[0, 1]\n",
            'main():\n bytes:byte[r"a\nb".len]=[0, 1, 2]\n',
            "main():\n use:uint=0\n _=use\n",
            "main():\n let:uint=0\n",
            "main():\n req:(uint)=0\n",
        )
        for program in unrepaired:
            source.write_text(program, encoding="utf-8")
            status, row = run(exe, source, *flags)
            if status != 1 or any(error["msg"] == message for error in row["errors"]):
                raise AssertionError((exe, row))


ERR_MOD = """type FeedErr = bad_feed
type FeedTyped = payload(uint)
type _Hidden = hidden_err
helper() int!FeedErr:
 fail bad_feed
"""

ALIASES = """import err_mod as feed
type Via = feed.FeedErr
type Combined = Via | local_err
from_upstream() int!feed.FeedErr:
 feed.helper()?
from_chain() int!Combined:
 feed.helper()?
local_only() int!Combined - feed.FeedErr:
 fail local_err
excluded() int!Combined - feed.FeedErr:
 feed.helper()?
"""


def run(exe: Path, source: Path, *flags: str) -> tuple[int, dict]:
    result = subprocess.run(
        [str(exe), "check", "--json", *flags, str(source)],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1"),
        capture_output=True,
        text=True,
        timeout=25,
        check=False,
    )
    require(result.stdout, (exe, result.stderr))
    return result.returncode, json.loads(result.stdout)


def diagnostic_signature(row: dict) -> list[tuple]:
    return [(e["code"], e["line"], e["col"], e["msg"]) for e in row.get("errors", [])]


def reserved_locals(exe: Path, source: Path) -> None:
    for name, annotation in (("pub", ""), ("pub", " uint"), ("fn", " uint"), ("fn", " fn(uint) uint")):
        source.write_text(f"main():\n  {name}{annotation} = 1\n  _ = {name}\n", encoding="utf-8")
        rc, row = run(exe, source)
        msg = f"'{name}' is reserved. Use a different name"
        require(rc == 1 and not row["ok"], (exe, row))
        require(diagnostic_signature(row) == [("E010", 2, 3, msg), ("E010", 3, 7, msg)], (exe, row))
    source.write_text("pub fn answer() uint: 7\nmain() uint:\n public_key fn() uint = answer\n public_key()\n", encoding="utf-8")
    rc, row = run(exe, source)
    require(rc == 0 and row["ok"], (exe, row))


INLINE_SEPARATOR = """choose(x uint) uint:
 n=0
 if x==1: n=1; n+=2
 elif x==2: n=4; n+=8
 elif x==3: n=16
 else: n=32
 n
"""

BRACED_SEPARATORS = """choose(x uint) uint:
 n=0
 if x==1 { n=1; n+=2 }
 elif x==2 { n=4; n+=8 }
 elif x==3: n=16
 else: n=32
 n
adjust(c bool) uint:
 n=0
 if true {
  if c: n+=1; n+=2
 }
 n
"""


def inline_branch_recovery(exe: Path, source: Path) -> None:
    nested = INLINE_SEPARATOR.replace("if x==1:", "if x!=0: if x==1:", 1)
    for program in (INLINE_SEPARATOR, nested):
        source.write_text(program, encoding="utf-8")
        rc, row = run(exe, source)
        expected = [
            ("E017", line, text.index(";") + 1)
            for line, text in enumerate(program.splitlines(), 1)
            if ";" in text
        ]
        require(rc == 1 and not row["ok"], (exe, row))
        require([e[:3] for e in diagnostic_signature(row)] == expected, (exe, row))
        require(all("{ ... }" in e["msg"] for e in row["errors"]), (exe, row))
    source.write_text(BRACED_SEPARATORS, encoding="utf-8")
    rc, row = run(exe, source)
    require(rc == 0 and row["ok"], (exe, row))


EMPTY_EXPRESSION = "expected an expression inside '()'"
EMPTY_HANDLER = ("empty parentheses do not yield a value. "
                 "Use '{}' if discarding the call result, or provide a fallback value")


QUALIFIED_TAG = "unexpected '.' in statement (use a tag without a module prefix, as in 'fail bad' or 'fail bad(helper.value())')"


def empty_failure_payload(compilers, source):
    guard = "guard(ok bool) uint!bad(uint):\n"
    message = "expected a payload inside '()'. Omit '()' for an error without a payload"
    implicit = "omit '()' for an error without a payload, or write 'else fail tag(value)'"
    cases = (
        ("read() uint!bad:\n fail api.bad\n", [(2, 10, QUALIFIED_TAG)]),
        ("read() uint!bad:\n fail api.value(1)\nmain(): _=()\n", [(2, 10, QUALIFIED_TAG), (3, 11, EMPTY_EXPRESSION)]),
        ("read() uint!bad(uint): fail bad()\nmain() uint:\n _=()\n 0\n",
         [(1, 32, message), (3, 4, EMPTY_EXPRESSION)]),
        (guard + " ok else fail bad( )\n 7\n", [(2, 18, message)]),
        (guard + " ok else bad()\n 7\n", [(2, 13, implicit)]),
        ("read() uint!bad|absent: fail bad\n"
         "recover() uint!other(uint): read() catch {bad: fail other(), absent: ()}\n",
         [(2, 58, message),
          (2, 70, EMPTY_HANDLER)]),
        ("read(v ?uint) uint!bad(uint):\n (v ?? fail bad())\n", [(2, 16, message)]),
        ("read() uint!bad(uint):\n fail bad(\n )\n", [(2, 10, message)]),
    )
    for body, diagnostics in cases:
        source.write_text(body, encoding="utf-8")
        for exe in compilers:
            rc, row = run(exe, source, "--warn-leaks")
            require(rc == 1 and not row["ok"], (exe, body, row))
            expected = [("E010", line, col, msg) for line, col, msg in diagnostics]
            require(diagnostic_signature(row) == expected, (exe, body, row))
    controls = (
        ("read() uint!bad: fail bad\nguard(ok bool) uint!bad:\n ok else bad\n 7\n", 0, []),
        ("struct Item: n uint\nItem.value() uint: n\nread() Item!lost: Item{1}\n"
         "f() uint!bad: read() !lost: fail bad.value()\n"
         "g() uint!bad: read() !lost: fail bad.n\n", 0, []),
        ("read() uint!bad(uint): fail bad(1)\n" + guard + " ok else fail bad(0)\n 7\n", 0, []),
        (guard + " ok else bad(1)\n 7\n", 1,
         [("E018", 2, 10, "a guard with a payload requires 'else fail tag(value)'")]),
    )
    for body, status, expected in controls:
        source.write_text(body, encoding="utf-8")
        for exe in compilers:
            rc, row = run(exe, source, "--warn-leaks")
            require(rc == status and row["ok"] == (status == 0), (exe, body, row))
            require(diagnostic_signature(row) == expected, (exe, body, row))


def typed_use_window(compilers, source):
    start = "struct Count: n uint\nmain() uses alloc {\n"
    rest = "\n _=b.as_str()\n}\nlater() uint: { n=4; n max=7; n }\n"
    annotation = " use b byte[none ?? {Count{1}.n}]"
    initializer = " = str.buf_with_cap(8)"
    typed = start + annotation + initializer + rest
    clean = start + " use b" + initializer + rest
    use_hint = "'use name = value' infers its type. For a record, write 'use name = Type{field=value}'"
    block_hint = "remove `:` before `{ ... }` for a statement block"
    use_error = ("E010", 3, 8, use_hint)
    block_error = ("E017", 6, 13, block_hint)
    cases = (
        (typed, [use_error, block_error]),
        (typed.replace("Count{1}.n", 'f"{none ?? {Count{1}.n}}".len'), [use_error, block_error]),
        (start + annotation + rest, [("E010", 3, 8, "expected `=`, found 'byte'"), block_error]),
        ("prior() uint: { 1 }\n" + typed, [
            ("E017", 1, 13, block_hint), ("E010", 4, 8, use_hint), ("E017", 7, 13, block_hint),
        ]),
        (typed.replace("struct Count: n uint", "struct Box<T>: value T").replace(
            "byte[none ?? {Count{1}.n}] =", "Box<Box<uint>>="), [use_error, block_error]),
        (clean, [block_error]),
        (clean.replace("later() uint:", "later() uint"), []),
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        for text, expected in cases:
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                rc, row = run(exe, source, *flags)
                if rc != bool(expected) or row["ok"] != (not expected) or diagnostic_signature(row) != expected:
                    raise AssertionError((exe, text, flags, rc, row))
                for error in row.get("errors", []):
                    if error["code"] == "E017":
                        line = error["line"]
                        at = sum(map(len, text.splitlines(keepends=True)[:line - 1])) + error["col"] - 1
                        fix = {"line": line, "p": [at, at + 1], "old": ":", "new": ""}
                        if text[at] != ":" or error["fix"] != fix:
                            raise AssertionError((exe, text, flags, error))


def optional_value_else(compilers, source):
    default = "struct Default: value uint\n"
    message = "use '??' for an optional fallback value, as in 'opt ?? fallback'"
    invalid = (
        ("import std/vec\nimport std/str\nmain() uses alloc:\n"
         " buckets = vec.new<vec.Vec<str.Buf>>()\n"
         " b = buckets.pop() else vec.new<str.Buf>()\n _ = b.len\n", 5, 20),
        (default + "f(x ?uint, d Default) uint:\n out = x else d.value\n out\n", 3, 10),
        (default + "f(x ?uint, d Default) uint: x else d.value\n", 2, 31),
        (default + "f(x ?uint, d Default) uint { return x else d.value + 2 }\n", 2, 39),
        ("f(x ?uint, d (uint,uint)) uint:\n out = x else d.0\n out\n", 2, 10),
    )
    controls = (
        ("f(x ?uint) uint!bad:\n out = x else bad\n out\n", 0, []),
        (default + "f(x ?uint, d Default) uint!bad(uint):\n out = x else fail bad(d.value)\n out\n", 0, []),
        (default + "f(x ?uint, d Default) uint:\n out = x else: d.value\n out\n", 0, []),
        (default + "f(x bool, d Default) uint: if x: 1 else: d.value\n", 0, []),
        (default + "f(x bool, d Default) uint: if x: 1 else d.value\n", 1,
         [("E010", 2, 36, "write 'else: ...' or 'else { ... }' for the other branch")]),
        (default + "f(x ?uint, d Default) uint!bad:\n out = x else fail d.bad\n out\n", 1,
         [("E010", 3, 21, QUALIFIED_TAG)]),
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        for text, line, col in invalid:
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                rc, row = run(exe, source, *flags)
                if rc != 1 or row["ok"] or diagnostic_signature(row) != [("E010", line, col, message)]:
                    raise AssertionError((exe, text, flags, rc, row))
                if "fix" in row["errors"][0]:
                    raise AssertionError((exe, text, flags, row))
            source.write_text(text.replace(" else ", " ?? "), encoding="utf-8")
            for exe in compilers:
                rc, row = run(exe, source, *flags)
                if rc or not row["ok"] or diagnostic_signature(row):
                    raise AssertionError((exe, text, flags, rc, row))
        for text, status, expected in controls:
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                rc, row = run(exe, source, *flags)
                if rc != status or row["ok"] != (status == 0) or diagnostic_signature(row) != expected:
                    raise AssertionError((exe, text, flags, rc, row))


def empty_parentheses(compilers, source):
    empty_failure_payload(compilers, source)
    heading = "read() uint!bad: fail bad\nmain() uint:\n"
    for body, expected in (
        (" _=read() !bad: ()\n 0\n", [(3, 17, EMPTY_HANDLER)]),
        (" n=read() !bad: ()\n n\n", [(3, 17, EMPTY_HANDLER)]),
        (" _=read() catch {bad: ()}\n 0\n", [(3, 23, EMPTY_HANDLER)]),
        (" n=read() catch bad: ()\n n\n", [(3, 22, EMPTY_HANDLER)]),
        (" _=read() !bad: () !other: ()\n 0\n", [(3, 17, EMPTY_HANDLER), (3, 28, EMPTY_HANDLER)]),
        (" _=read() !bad: () + 7\n 0\n", [(3, 17, EMPTY_EXPRESSION)]),
        (" _=(())\n _=( )\n 0\n", [(3, 5, EMPTY_EXPRESSION), (4, 4, EMPTY_EXPRESSION)]),
    ):
        source.write_text(heading + body, encoding="utf-8")
        results = [run(exe, source) for exe in compilers]
        require(results[0] == results[1], results)
        rc, row = results[0]
        require(rc == 1 and not row["ok"], row)
        require(diagnostic_signature(row) == [("E010", ln, col, msg) for ln, col, msg in expected], row)
    for body in (" _=read() !bad: {}\n 0\n", " n=read() !bad: (7)\n n\n"):
        source.write_text(heading + body, encoding="utf-8")
        for exe in compilers:
            require(run(exe, source) == (0, {"ok": True}), (exe, body))


def string_newline_hints(compilers, source):
    cases = (
        ('main() uses alloc:\n _="alpha\nbeta"\n', "unescaped newline in string literal, use '\\n' for a line break"),
        ('main() uses alloc:\n _=f"alpha {1}\nbeta"\n', "unescaped newline in f-string literal, use '\\n' for a line break"),
    )
    for body, message in cases:
        source.write_text(body, encoding="utf-8")
        results = [run(exe, source) for exe in compilers]
        require(results[0] == results[1], results)
        rc, row = results[0]
        require(rc == 1 and not row["ok"], row)
        require(row["errors"][0]["code"] == "E003" and row["errors"][0]["msg"] == message, row)


def typed_tail_recovery(compilers, source):
    for ty in ("Box<u8>", "Box<Box<u8>>"):
        statement = f" return a as {ty}=1"
        source.write_text(f"struct Box<T>: a T\nf(a {ty}) {ty}:\n{statement}\n", encoding="utf-8")
        expected = [("E010", 3, statement.index("=") + 1, "unexpected '=' in statement")]
        for exe in compilers:
            rc, row = run(exe, source)
            actual = diagnostic_signature(row)
            if rc != 1 or actual != expected:
                raise AssertionError((exe, ty, expected, actual))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-parser-hints-") as raw:
        root = Path(raw)
        tuple_src = root / "tuple.qq"
        tuple_src.write_text(TUPLE, encoding="utf-8")
        (root / "err_mod.qq").write_text(ERR_MOD, encoding="utf-8")
        alias_src = root / "main.qq"
        alias_src.write_text(ALIASES, encoding="utf-8")
        compilers = (args.qqc.resolve(), args.qq.resolve())
        empty_parentheses(compilers, root / "empty-parens.qq")
        string_newline_hints(compilers, root / "string-newline.qq")
        typed_tail_recovery(compilers, root / "typed-tail.qq")
        typed_use_window(compilers, root / "typed-use-window.qq")
        optional_value_else(compilers, root / "optional-value-else.qq")
        for exe in compilers:
            inline_branch_recovery(exe, root / "inline.qq")
        for exe in compilers:
            rc, row = run(exe, tuple_src)
            errors = row.get("errors", [])
            require(rc != 0 and not row.get("ok", True), (exe, row))
            require([e.get("code") for e in errors].count("E010") == 1, (exe, row))
            require(all(e.get("code") != "E012" for e in errors), (exe, row))
            require("Use `if pair = value: a, b = pair`" in errors[0].get("msg", ""), (exe, row))
            alias_src.write_text(ALIASES, encoding="utf-8")
            rc, row = run(exe, alias_src)
            require(rc != 0 and diagnostic_signature(row)[0][0] == "E104", (exe, row))
            tuple_binding_recovery(exe, root / "paren_tuple.qq")
            local_const_recovery(exe, root / "local-const.qq")
            typed_local_colon(exe, root / "local-type-colon.qq")
        bad_aliases = (
            ("type Via = feed.NoSuch\n", "E108"),
            ("type Via = feed.NoSuch | feed.NoSuch\n", "E108"),
            ("bad() int!feed.NoSuch - feed.NoSuch:\n 0\n", "E108"),
            ("type Via = feed._Hidden\n", "E113"),
            ("bad() int!feed.NoSuch:\n 0\n", "E108"),
            ("bad() int!feed._Hidden:\n 0\n", "E113"),
            ("bad() int!other.FeedErr:\n 0\n", "E108"),
            ("bad() int!feed.FeedErr(uint):\n 0\n", "E010"),
            ("bad() int!local_err - feed.FeedErr(uint):\n fail local_err\n", "E010"),
            ("bad() int!local_err - feed.NoSuch:\n fail local_err\n", "E108"),
        )
        for body, code in bad_aliases:
            paired = []
            alias_src.write_text("import err_mod as feed\n" + body, encoding="utf-8")
            for exe in compilers:
                rc, row = run(exe, alias_src)
                diag = diagnostic_signature(row)
                require(rc != 0 and len(diag) == 1 and diag[0][0] == code, (exe, body, row))
                paired.append(diag)
            require(paired[0] == paired[1], (body, paired))
        generic_bodies = (
            "bad<T>(x T) int!feed.NoSuch|feed.NoSuch: 0\nmain():\n _=bad(1)\n _=bad(true)\n",
            "struct Box: value int\nBox.bad<T>(x T) int!feed.NoSuch: 0\nmain():\n b=Box{value=0}\n _=b.bad(1)\n _=b.bad(true)\n",
        )
        for body in generic_bodies:
            alias_src.write_text("import err_mod as feed\n" + body, encoding="utf-8")
            paired = []
            for exe in compilers:
                rc, row = run(exe, alias_src)
                diag = diagnostic_signature(row)
                require(rc != 0 and len(diag) == 1 and diag[0][0] == "E108", (exe, body, row))
                paired.append(diag)
            require(paired[0] == paired[1], (body, paired))
        alias_src.write_text("import err_mod as feed\ntype A = feed.NoA | B\ntype B = feed.NoB | A\n", encoding="utf-8")
        expected_codes = ["E108", "E117", "E108", "E117"]
        paired = []
        for exe in compilers:
            rc, row = run(exe, alias_src)
            diag = diagnostic_signature(row)
            require(rc != 0 and [e[0] for e in diag] == expected_codes, (exe, row))
            require("NoA" in diag[0][3] and "NoB" in diag[2][3], (exe, row))
            require(diag[0][1] < diag[2][1], (exe, row))
            paired.append(diag)
        require(paired[0] == paired[1], paired)
        alias_src.write_text("bad() int!ghost.Missing:\n 0\n", encoding="utf-8")
        paired = []
        for exe in compilers:
            rc, row = run(exe, alias_src)
            diag = diagnostic_signature(row)
            require(rc != 0 and diag and diag[0][0] == "E108", (exe, row))
            paired.append(diag)
        require(paired[0] == paired[1], paired)
        alias_src.write_text("import err_mod as feed\ntyped() uint!feed.FeedTyped:\n fail payload(7)\n", encoding="utf-8")
        for exe in compilers:
            rc, row = run(exe, alias_src)
            require(rc == 0 and row.get("ok", False), (exe, row))
        (root / "left.qq").write_text("type Shared = left_err\n", encoding="utf-8")
        (root / "right.qq").write_text("type Shared = right_err\n", encoding="utf-8")
        alias_src.write_text("import left.*\nimport right.*\ntype Via = Shared\nbad() int!Shared:\n 0\n", encoding="utf-8")
        paired = []
        for exe in compilers:
            rc, row = run(exe, alias_src)
            diag = diagnostic_signature(row)
            require(rc != 0 and diag and diag[0][0] == "E118", (exe, row))
            paired.append(diag)
        require(paired[0] == paired[1], paired)
        for exe in compilers:
            reserved_locals(exe, root / "local_keyword.qq")
    print("PASS parser recovery and qualified error-alias diagnostics")


if __name__ == "__main__":
    main()
