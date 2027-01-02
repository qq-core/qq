#!/usr/bin/env python3
"""Keep braced match recovery local to the malformed arm in both compilers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
PAD = '''enum V: Int(int), Other
report(s str) {}
width(v V) uint:
 w=match v {
  .Int(n):
   if n < 0 || n > 1024:
    report("bad width")
    return 0
   n as uint
  _:
   report("expected integer")
   return 0
 }
 w
'''
NESTED = PAD.replace("1024:", "1024 {").replace("   n as", "   }\n   n as")
BRACED = NESTED.replace(".Int(n):", ".Int(n) {").replace("  _:", "  }\n  _ {").replace("\n }\n", "\n  }\n }\n")
WILD = '''f(v V):
 match v {
  _:
  .Other: return
 }
enum V: Other
report(a,b uint) {}
'''


def statement(source):
    return source.replace(" w=match", " match").replace("   n as", "   return n as").removesuffix(" w\n")


def cases():
    tick = "tick() {}\n"
    yield "void_input_block", tick + "main(): match tick() { _ {} }\n", [("E116", 2, 15)]
    yield "void_input_value", tick + "main() int: match tick() { _: 7 }\n", [("E116", 2, 19)]
    yield "void_input_nested", tick + "main(): match (match true { _: tick() }) { _ {} }\n", [("E116", 2, 16)]
    yield "bad_input_call", tick + "main(): match tick(1) { true {} _ {} }\n", [("E111", 2, 15)]
    yield "continued_alternatives", """keyword(s str) bool:
 match s:
  "workflow" | "var"
  | "state"
  | "terminal": true
  _: false
""", []
    indented = """pick(x uint) uint:
 match x:
  1
   | 2
   | 3:
    10
  4
   | 5: 20
  _: 0
"""
    yield "indented_alternatives", indented, []
    yield "indented_sibling", indented.replace("  _: 0", "   6: 30\n  _: 0"), [("E016", 9, 4)]
    yield "flat_arm_body", indented.replace("    10", "   10"), [("E016", 6, 4)]
    bound = """enum Token: Word(uint), Number(uint), End
read(t Token) uint:
 match t {
  .Word(n)
    | .Number(n): n
  .End: 0
 }
"""
    yield "continued_bindings", bound, []
    yield "continued_binding_names", bound.replace(".Number(n)", ".Number(m)"), [("E116", 5, 7)]
    yield "continued_variant", bound.replace(".Number(n)", ".Missing(n)"), [("E107", 5, 7)]
    yield "continued_arity", bound.replace(".Number(n)", ".Number(n,m)"), [("E111", 5, 7)]
    yield "continued_literals", """read(b byte) uint:
 match b:
  0
   | 256
   | true: 1
  _: 0
""", [("E116", 4, 6), ("E116", 5, 6)]
    for name, form in (("value", str), ("statement", statement)):
        yield name, form(PAD), [("E016", 5, 10), ("E016", 10, 4)]
        yield name + "_nested", form(NESTED), [("E016", 5, 10), ("E016", 11, 4)]
        yield name + "_braced", form(BRACED), []
        yield name + "_indented", form(PAD.replace("match v {", "match v:").replace("\n }\n", "\n")), []
    payload = """enum Inner: Nested(uint)
enum Cmd: Serve(Inner), Stop
enum Res: Ok(uint,Cmd), Bad
f(x Res) uint:
 match x:
  .Ok(tag,INNER): 1
  .Bad: 0
"""
    for name, inner in (("dot", ".Serve(n)"), ("qualified", "Cmd.Serve(n)"), ("bare", "Serve(n)"),
                        ("unit", ".Stop"), ("deep", ".Serve(.Nested(n))")):
        yield "nested_payload_" + name, payload.replace("INNER", inner), [("E011", 6, 11)]
    following = payload.replace("Ok(uint,Cmd)", "Ok(uint,Cmd,uint)")
    for name, gap in (("comma", ","), ("space", " ")):
        yield "nested_payload_" + name, following.replace("INNER", ".Serve(n)" + gap + "tail"), [("E011", 6, 11)]
    yield "nested_payload_space_before", payload.replace("tag,INNER", "tag .Serve(n)"), [("E011", 6, 11)]
    yield "direct_payload", payload.replace("INNER", "cmd"), []
    yield "literal_payload", payload.replace("INNER", "42"), [("E011", 6, 11)]
    yield "nested_braced_sibling", """enum Cmd: Serve(uint), Stop
enum Res: Ok(Cmd,uint), Other(uint), Bad
f(x Res) uint: match x { .Ok(.Serve(n),tag) => tag, .Other(42) => 0, .Bad => 0 }
""", [("E011", 3, 30), ("E011", 3, 60)]
    # A mismatched return should underline its value, including in a guard.
    yield "return_value", "main() uint: match 1 { 0: { return true }, _: 5 }\n", [("E116", 1, 36)]
    yield "guard_value", "f(v bool) uint:\n v else return true\n 1\n", [("E116", 2, 16)]
    yield "tuple_value", "f() (uint,uint): return (  true,2)\n", [("E116", 1, 28)]
    yield "inferred_return", 'f(x bool):\n if x: return true\n return "bad"\n', [("E116", 3, 9)]
    prefix = "f(x,y bool):\n if x: return true\n "
    for name, tail in (("if", 'if y { "yes" } else { "no" }'),
                       ("match", 'match y { true: "yes", false: "no" }'),
                       ("trust", 'trust { "yes" }')):
        yield "inferred_tail_" + name, prefix + tail + "\n", [("E116", 3, 2)]
    yield "coherent_tail", prefix + "if y { true } else { false }\n", []
    # A sibling missing its delimiter may have the same spelling as the previous binding.
    yield "sibling", '''enum V: Int(int), Other
f(v V) int:
 w=match v {
  .Int(n):
   if n<0: return 0
  n
  .Other: 1
 }
 w
''', [("E016", 4, 10), ("E010", 6, 4)]
    yield "empty", WILD, [("E016", 3, 4)]
    yield "literal", WILD.replace("  .Other: return", "   0"), [("E016", 4, 4), ("E010", 4, 5)]
    yield "nonempty", WILD.replace("  .Other: return", "   report((1+2),3)"), [("E016", 3, 4)]
    bare = "main():\n match 1:\n  0: _\n  _: _\n"
    yield "bare_underscore", bare, [("E108", 3, 6), ("E108", 4, 6)]
    yield "empty_braces", bare.replace(": _", ": {}"), []
    for name, arm, repaired in (("braced", "0 { _ }", "0 {}"), ("arrow", "0 => { _ }", "0 => {}")):
        match = f"main(): match 1 {{ {arm}, _ {{}} }}\n"
        yield f"{name}_underscore", match, [("E108", 1, match.index("_") + 1)]
        yield f"{name}_empty", match.replace(arm, repaired), []
    indented = "main():\n match 1:\n  0:\n   _\n  _: {}\n"
    yield "indented_underscore", indented, [("E108", 4, 4)]
    yield "indented_empty", indented.replace("0:\n   _", "0: {}"), []
    yield "bound_underscore", "const _ uint = 9\n" + bare, []
    yield "value_underscore", "calc(v uint) uint:\n match v:\n  0: _\n  _: 1\n", [("E108", 3, 6)]
    yield "nested_underscore", bare.replace("0: _", "0: _ + 3").replace("_: _", "_: {}"), [("E108", 3, 6)]
    yield "nested_match_underscore", """main():
 match 1:
  0:
   match 2:
    0: _
    _: _
  _: _
""", [("E108", 5, 8), ("E108", 6, 8), ("E108", 7, 6)]
    inferred = bare.replace("main():", "main():\n if false: return 7")
    yield "inferred_underscore", inferred, [("E108", 4, 6), ("E108", 5, 6)]
    yield "peer_underscore", bare.replace("_: _", "_: 7"), [("E108", 3, 6)]
    check = "\nmain() uses panic: assert(value(0)==1 && value(7)==2)\n"
    yield "else_indent", "value(x uint) uint:\n match x:\n  0: return 1\n  else: return 2" + check, [("E011", 4, 3)]
    yield "else_inline", "value(x uint) uint: match x { 0: 1, else: 2 }" + check, [("E011", 1, 37)]
    yield "else_arrow", "value(x uint) uint: match x { 0 => 1, else => 2 }" + check, [("E011", 1, 39)]
    yield "else_block", "value(x uint) uint: match x { 0 { 1 }, else { 2 } }" + check, [("E011", 1, 40)]
    yield "or_keyword", "value(x uint) uint: match x { 0 | else: 1, _: 2 }\n", [("E011", 1, 35)]

    parts = """struct Part: n int
Part.close(): _=n
enum Pair: Left(Part,Part), Right(Part,Part)
f(pair Pair):
 match pair:
"""
    for name, arm, expected in (
        ("same", ".Left(a,_) | .Right(_,a) | Pair.Left(a,_): _=a.n", []),
        ("shift", ".Left(a,_) | .Right(_,a) | Pair.Left(_,a): _=a.n", [("E116", 6, 30)]),
        ("later", ".Left(a,_) | .Right(_,a) | Right(a,_): _=a.n", [("E116", 6, 30)]),
        ("swap", ".Left(a,b) | .Left(b,a): _=a.n+b.n", [("E116", 6, 16)]),
        ("ignored", ".Left | .Left(_,_): return", []),
    ):
        yield "repeat_" + name, parts + "  " + arm + "\n  _: return\n", expected


def check_qualified_match_variants(compilers, root, env):
    (root / "api.qq").write_text("enum Route<T>: Accept(T), Skip(T), Stop\n", encoding="utf-8")
    forms = (
        ("""import std/xml
pick(v xml.TokKind) uint:
 match v:
  xml.TokKind.start
   | xml.TokKind.eof: 7
  _: 3
main() uint: pick(xml.TokKind.eof)
""", "xml.TokKind", ("start", "eof")),
        ("""import api as wire
pick(v wire.Route<uint>) uint:
 match v { wire.Route.Accept(n) | wire.Route.Skip(n) => n, _ => 3 }
main() uint: pick(wire.Route<uint>.Accept(7))
""", "wire.Route", ("Accept", "Skip")),
        ("""import std/xml
pick(v xml.TokKind) uint:
 match v {
  xml.TokKind.start
  | .eof => 7, _ => 3
 }
main() uint: pick(xml.TokKind.eof)
""", "xml.TokKind", ("start",)),
    )
    source = root / "qualified_variants.qq"
    for invalid, prefix, names in forms:
        expected = []
        repaired = invalid
        for name in names:
            key = f"{prefix}.{name}"
            start = invalid.index(key) + len(prefix)
            line = invalid.count("\n", 0, start) + 1
            col = start - invalid.rfind("\n", 0, start)
            msg = f"write '.{name}' in a match pattern. The matched value supplies the enum type"
            expected.append(("E010", line, col, msg))
            repaired = repaired.replace(key, f".{name}", 1)
        for text, want in ((invalid, expected), (repaired, [])):
            source.write_text(text, encoding="utf-8")
            for exe in compilers:
                for mode in ([], ["--safety-cfg-cutover"]):
                    p = subprocess.run([exe, "check", *mode, "--json", source.name], cwd=root,
                                       env=env, capture_output=True, text=True, timeout=20)
                    report = json.loads(p.stdout)
                    found = [(d["code"], d["line"], d["col"], d["msg"]) for d in report.get("errors", [])]
                    if (p.returncode, report.get("ok"), found) != (int(bool(want)), not want, want):
                        raise AssertionError((exe, mode, source, p.stdout, p.stderr, want))
                if not want:
                    p = subprocess.run([exe, "run", "-t", "interp", source.name], cwd=root, env=env,
                                       capture_output=True, text=True, timeout=20)
                    if (p.returncode, p.stdout, p.stderr) != (7, "", ""):
                        raise AssertionError((exe, source, p))


EMPTY_ARM_HINTS = {"bare_underscore", "braced_underscore", "arrow_underscore", "indented_underscore",
                   "nested_match_underscore"}


def check_plain_errors(exe, source, sites, message, env):
    expected = [f"{source.name}:{line}:{col}: error[{code}]: {message}" for code, line, col in sites]
    for cmd in (["check"], ["check", "--safety-cfg-cutover"], ["build"]):
        result = subprocess.run([exe, *cmd, source.name], cwd=source.parent,
                                env=env, capture_output=True, text=True, timeout=20)
        lines = [line for line in (result.stderr + result.stdout).splitlines() if ": error[" in line]
        if result.returncode != 1 or lines != expected:
            raise AssertionError((exe, cmd, result))


def braced_record_cases():
    body = '''struct Pair:
 x uint
 y uint
mark() {}
make() Pair: Pair{10 20}
pick(x bool) Pair:
 match x:
  true: {
   mark()
   make()
  }
  false: make()
main() int:
 p = pick(true)
 if p.x == 10 && p.y == 20: return 0
 1
'''
    pair = "type mismatch: expected 'uint', got 'Pair'"
    void = "type mismatch: expected 'uint', got 'void'"
    hint = " (remove ':' before '{ ... }' to write a match arm block)"
    ordinary = [("E116", 9, 4, void), ("E116", 10, 4, pair)]
    repair = ("E017", 8, 7, "remove ':' before '{ ... }' to write a match arm block")
    yield "record_mistaken_for_arm", body, [repair]
    yield "record_arm_bad_scrutinee", body.replace("match x:", "match missing:"), [
        ("E108", 7, 8, "undefined identifier 'missing'"), repair]
    yield "record_arm_and_sibling", body.replace("false: make()", "false: missing"), [
        ("E116", 9, 4, void + hint), ("E116", 10, 4, pair), ("E108", 12, 10, "undefined identifier 'missing'")]
    yield "record_arm_repaired", body.replace("true: {", "true {"), []
    for name, field in (("separator", "mark()"), ("trailing_comma", "make()")):
        yield "record_arm_" + name, body.replace(f"   {field}\n", f"   {field},\n"), ordinary
    yield "record_arm_with_call", body.replace("pick(x", "with(n uint) Pair: Pair{n 20}\npick(x").replace(
        "   make()", "   with(10)"), [("E116", 10, 4, void), ("E116", 11, 4, pair)]
    yield "valid_positional_arm", body.replace("mark() {}", "mark() uint: 10").replace(
        "   make()", "   20"), []
    binding = '''show(s str) {}
main():
 match true:
  _: {
   msg = "usage"
   show(msg)
  }
'''
    use = ("E108", 6, 9, "undefined identifier 'msg'")
    record = "struct literal requires a struct type"
    yield "record_arm_binding", binding, [use, ("E116", 4, 6, record + hint)]
    yield "record_binding_repaired", binding.replace("_: {", "_ {"), []
    for name, text in (("comma", binding.replace('"usage"', '"usage",')), ("colon", binding.replace("msg =", "msg:"))):
        yield "record_binding_" + name, text, [use, ("E116", 4, 6, record)]
    yield "record_binding_discard", binding.replace("msg", "_"), [
        ("E108", 6, 9, "undefined identifier '_'"), ("E116", 4, 6, record)]
    yield "record_binding_initializer", binding.replace('"usage"', 'msg + "!"'), [
        ("E108", 5, 10, "undefined identifier 'msg'"), use, ("E116", 4, 6, record)]
    outer = binding.replace(" match true:", ' msg = "outer"\n match true:')
    yield "record_binding_outer", outer, [("E116", 5, 6, record)]
    yield "record_binding_typo", outer.replace(" msg =", " msgs =", 1), [
        ("E108", 7, 9, "undefined identifier 'msg' (try 'msgs')"), ("E116", 5, 6, record)]


def check_braced_records(exe, root, env):
    for name, text, expected in braced_record_cases():
        source = root / (name + ".qq")
        source.write_text(text, encoding="utf-8")
        for mode in ([], ["--safety-cfg-cutover"]):
            result = subprocess.run([exe, "check", *mode, "--json", "--fix", "--dry-run", source.name],
                                    cwd=root, env=env, capture_output=True, text=True, timeout=20)
            report = json.loads(result.stdout)
            sites = [(d["code"], d["line"], d["col"], d["msg"]) for d in report.get("errors", [])]
            actual = (result.returncode, sites, report.get("edits", []))
            edits = []
            if any(code == "E017" for code, *_ in expected):
                colon = text.encode().index(b"true:") + len(b"true")
                edits = [{"file": source.name, "p": [colon, colon + 1], "s": ""}]
            if actual != (int(bool(expected)), expected, edits):
                raise AssertionError((exe, name, mode, actual, expected))
            if edits or name == "record_arm_binding":
                plain = subprocess.run([exe, "check", *mode, source.name], cwd=root, env=env,
                                       capture_output=True, text=True, timeout=20)
                errors = [line for line in plain.stderr.splitlines() if ": error[" in line]
                want = [f"{source.name}:{line}:{col}: error[{code}]: {msg}" for code, line, col, msg in expected]
                if (plain.returncode, errors) != (1, want):
                    raise AssertionError((exe, name, mode, plain))
        if not expected:
            run = subprocess.run([exe, "run", "-t", "interp", source.name], cwd=root, env=env,
                                 capture_output=True, text=True, timeout=20)
            if (run.returncode, run.stdout, run.stderr) != (0, "", ""):
                raise AssertionError((exe, name, run))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-match-") as td:
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            check_braced_records(exe, Path(td), env)
        for name, text, expected in cases():
            source = Path(td) / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            edits = []
            if name == "empty":
                colon = text.index("_:") + 1
                edits = [([colon, colon + 1], ": {}")]
            wildcard_edit = name.startswith("else_")
            if wildcard_edit:
                start = text.encode().index(b"else")
                edits = [([start, start + 4], "_")]
            for exe in (args.qqc.resolve(), args.qq.resolve()):
                result = subprocess.run([exe, "check", "--json", "--fix", "--dry-run", source.name],
                                        cwd=td, env=env, capture_output=True, text=True, timeout=20)
                assert result.returncode == int(bool(expected)), result
                report = json.loads(result.stdout)
                rows = report.get("errors", [])
                sites = [(d["code"], d["line"], d["col"]) for d in rows]
                fixes = [(e["p"], e["s"]) for e in report.get("edits", [])]
                assert (sites, fixes) == (expected, edits), (exe, name, sites, fixes)
                if name.endswith("_underscore") and rows:
                    message = "undefined identifier '_'"
                    if name in EMPTY_ARM_HINTS:
                        message += " (replace the whole arm body with '{}' on the header line)"
                    assert all(row["msg"] == message for row in rows), (exe, name, rows)
                    check_plain_errors(exe, source, sites, message, env)
                if name.startswith("void_input_"):
                    message = "match requires a value, got 'void'"
                    if len(rows) != 1 or rows[0]["msg"] != message:
                        raise AssertionError((exe, name, rows))
                    check_plain_errors(exe, source, sites, message, env)
                if wildcard_edit:
                    row, = rows
                    assert row["msg"] == "use '_' for the catch-all match arm", (exe, name, row)
                    raw = text.encode()
                    assert source.read_bytes() == raw, (exe, name, result)
                    applied = subprocess.run([exe, "check", "--json", "--fix", "--atomic", source.name],
                                             cwd=td, env=env, capture_output=True, text=True, timeout=20)
                    assert applied.returncode == 0 and json.loads(applied.stdout) == {"ok": True, "fixed": 1}, applied
                    assert source.read_bytes() == raw[:start] + b"_" + raw[start + 4:], applied
                    run = subprocess.run([exe, "run", "-t", "interp", source.name],
                                         cwd=td, env=env, capture_output=True, text=True, timeout=20)
                    assert run.returncode == 0, (exe, name, run)
                    source.write_text(text, encoding="utf-8")
                if name.startswith("inferred_tail_"):
                    row, = rows
                    assert row["msg"] == "incompatible return types 'bool' and 'str'", (exe, name, row)
        check_qualified_match_variants((args.qqc.resolve(), args.qq.resolve()), Path(td), env)
    print("PASS match diagnostics, sibling recovery and wildcard fixes in both compilers")


if __name__ == "__main__":
    main()
