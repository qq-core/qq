#!/usr/bin/env python3
"""Check E116 diagnostics and repairs for conditions, ordering and catch expressions."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
OPTION = ". Use '!= none' to test for a value"
OPTION_BOOL = ". Use '?? false' to treat absence as false, or '!= none' to test for a value"
NUMBER = ". Use '!= 0' to test for a nonzero value"
LENGTH = ". Use '(value).len != 0' to test for a nonempty value"
CONDITION = "f(v {type}) bool: if @: true else: false\n"
CASES = (
    (CONDITION.format(type="?uint"), "v", "?uint", OPTION, ("v != none",)),
    (CONDITION.format(type="?bool"), "v", "?bool", OPTION_BOOL, ("v ?? false", "v != none")),
    ("f(v ?uint) uint req (@): 0\n", "v", "?uint", OPTION, ("v != none",)),
    (CONDITION.format(type="uint"), "v", "uint", NUMBER, ("v != 0",)),
    (CONDITION.format(type="f32"), "v", "f32", NUMBER, ("v != 0",)),
    (CONDITION.format(type="str"), "v", "str", LENGTH, ("(v).len != 0",)),
    (CONDITION.format(type="const []byte"), "v", "const []byte", LENGTH, ("(v).len != 0",)),
    (CONDITION.format(type="uint[2]"), "v", "uint[2]", LENGTH, ("(v).len != 0",)),
    (CONDITION.format(type="*uint[2]"), "*v", "uint[2]", LENGTH, ("(*v).len != 0",)),
    (CONDITION.format(type="?str"), 'v ?? ""', "str", LENGTH, ('(v ?? "").len != 0',)),
    ("struct S: n uint\n" + CONDITION.format(type="S"), "v", "S", "", ()),
)
FORMATS = (("--json",), ("--safety-cfg-cutover", "--json"), ("--compact",))


def check(tools, path, settings, source, expected=None):
    errors = []
    if expected is not None:
        offset = source.index("@")
        line = source.count("\n", 0, offset) + 1
        col = offset - source.rfind("\n", 0, offset)
        source = source.replace("@", "", 1)
        errors.append({"level": "error", "code": "E116", "file": path.name, "line": line, "col": col, "msg": expected})
    path.write_text(source, encoding="utf-8")
    for flags in FORMATS:
        results = []
        for tool in tools:
            result = subprocess.run([tool, "check", *flags, path.name], cwd=path.parent,
                                    env=settings, capture_output=True, text=True, timeout=20)
            results.append((result.returncode, result.stdout, result.stderr))
        rc, out, err = results[0]
        if results[0] != results[1] or rc != int(expected is not None):
            raise AssertionError((source, flags, results))
        if "--json" not in flags:
            if expected is not None and expected not in out + err:
                raise AssertionError((source, flags, results))
            continue
        report = json.loads(out)
        if err or report["ok"] is not (expected is None) or report.get("errors", []) != errors:
            raise AssertionError((source, flags, results))


def ordering(tools, path, settings):
    for op in ("<", "<=", ">", ">="):
        message = f"to order byte views, use 'str.cmp(a, b) {op} 0'"
        check(tools, path, settings, f"order(a, b str) bool: @a {op} b\n", message)
    check(tools, path, settings, "order(a, b, c str) bool: @a < b < c\n",
          "split chained byte comparisons with '&&'. For ordering, compare each 'str.cmp(a, b)' result with 0")
    repair = '''import std/str
order(a, b, c str) bool: str.cmp(a, b) < 0 && str.cmp(b, c) < 0
same(a, b str) bool: a == b
different(a, b str) bool: a != b
'''
    check(tools, path, settings, repair)


def condition_binding(tools, path, settings):
    rule = "condition binding requires an optional or non-floating scalar"
    for ty, expr, header in (
        ("str", 'str.trim(v)', "if rest = "),
        ("const []byte", "v", "while rest = "),
    ):
        prefix = f"import std/str\nprobe(v {ty}):\n "
        source = prefix + header + "@" + expr + ": return\n"
        msg = f"{rule}, got '{ty}'. Use a plain assignment or bind '?{ty}' to test for a value"
        check(tools, path, settings, source, msg)
        check(tools, path, settings, prefix + "rest = " + expr + "\n")
        check(tools, path, settings, f"probe(v ?{ty}):\n {header}v: return\n")
    for module, header, call, args in (
        ("std/str", "if rest = ", "str.strip_prefix", 'v, "-"'),
        ("std/str as text", "while rest = ", "text.strip_suffix", 'suf="-", s=v'),
    ):
        prefix = f"import {module}\nprobe(v str):\n {header}"
        name = call.split(".")[1]
        msg = f"{rule}, got 'str'. Use '{name}_opt' from 'std/str' to bind only on a match"
        check(tools, path, settings, f"{prefix}@{call}({args}): return\n", msg)
        check(tools, path, settings, f"{prefix}{call}_opt({args}): return\n")
    decl = "strip_prefix(s, pre str) str: s\n"
    probe = 'probe(v str):\n if rest = @strip_prefix(v, "-"): return\n'
    msg = f"{rule}, got 'str'. Use a plain assignment or bind '?str' to test for a value"
    check(tools, path, settings, "import std/str.*\n" + decl + probe, msg)
    sdk = path.parent / "sdk"
    sdk.mkdir()
    for sibling in ("", "strip_prefix_opt(s, pre str) str: s\n"):
        (sdk / "str.qq").write_text(decl + sibling, encoding="utf-8")
        check(tools, path, dict(settings, QQ_STD=str(sdk)), "import std/str.*\n" + probe, msg)
    check(tools, path, settings, "done(): return\nf(): if x = @done(): return\n",
          "condition binding requires a value, got 'void'")


def caught_else(tools, path, settings):
    before = 'parse_num(s str) uint !bad:\n if s.len==0: fail bad\n s.len\ntest "guard":\n _ = '
    guard = ' else { return }\n'
    catch = 'parse_num("") catch { bad: 0 }'
    msg = "catch yields 'uint'. 'else' requires an optional. Remove 'else' or use an optional result"
    check(tools, path, settings, before + "@" + catch + guard, msg)
    check(tools, path, settings, before + "((@" + catch + "))" + guard, msg)
    check(tools, path, settings, before + catch + "\n")
    check(tools, path, settings, before.replace(" uint ", " ?uint ") + catch.replace("bad: 0", "bad: none") + guard)
    invalid = "catch arm must yield a value of type 'uint' or diverge"
    check(tools, path, settings, before + "@" + catch.replace("bad: 0", "bad: {}") + guard, invalid)
    fallible = "cannot use 'else' on a fallible expression (use '!_: ...' or 'catch { _: ... }' for errors, 'else' is for '?T' optionals)"
    check(tools, path, settings, before + '@parse_num("")' + guard, fallible)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    tools = (args.qqc.resolve(), args.qq.resolve())
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-condition-hints-") as directory:
        path = Path(directory) / "condition.qq"
        for marked, operand, ty, hint, repairs in CASES:
            msg = f"condition must have type 'bool', got '{ty}'{hint}"
            check(tools, path, settings, marked.replace("@", "@" + operand), msg)
            for repair in repairs:
                check(tools, path, settings, marked.replace("@", repair))
        check(tools, path, settings, CONDITION.format(type="bool").replace("@", "v"))
        ordering(tools, path.with_name("main.qq"), settings)
        condition_binding(tools, path, settings)
        caught_else(tools, path, settings)
    print("PASS E116 diagnostics and repairs across both compilers and three output modes")


if __name__ == "__main__":
    main()
