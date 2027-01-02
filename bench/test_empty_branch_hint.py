#!/usr/bin/env python3
"""Check the missing-body hint for statement branches in both compilers."""

import argparse
from pathlib import Path
import tempfile

from test_parser_hints import ROOT, diagnostic_signature, run

HINT = "expected indented block. If no value is required, replace ':' with '{}'"
BRACED_HINT = "indented ':' blocks are not allowed inside '{ ... }'. Use '{ ... }' for the branch body"
HEAD = "choose(opt ?uint) uint:\n"
TAIL = " 1\n"
BRANCHES = (
    (" if _=opt@\n else: return 0\n", 3),
    (" if _=opt@\n elif true: return 0\n", 3),
    (" if _=opt: return 1\n elif true@\n else: return 0\n", 4),
)
VALUE = """choose(ok bool) uint:
 out=if ok:
 else: 0
 out
"""
HANDLER = """read() uint!bad: fail bad
choose(ok bool) uint:
 @OPEN@read() !bad: {
@BODY@
  0
 }@CLOSE@
"""
INDENTED = """  if ok:
   7
  else { 9 }"""
BRACED = """  if ok {
   return 7
  } else {
   return 9
  }"""

# The raw literal closes on a shallower line but its postfix still belongs to the body.
FSTR_BRANCHES = r"""  if (ok && (\"β\" == \"β\")):
   r\"first
\".len
  elif false:
   8
  else { 9 }"""
# The lone closer belongs to the enclosing handler.
ENCLOSING_BRACE = """read() uint!bad: fail bad
choose(ok bool) uint:
 value = read() !bad: {
  if ok:
   {
 }
 x = (?)
 value
"""

CALLBACK = """call(f Fn(int) int) int: f(1)
probe() int: call(|n| {
 if n < 0:
  return -1
 if n > 0:
  return 1
 0
})
"""


def check_braced_callback(compiler: Path, source: Path):
    source.write_text(CALLBACK, encoding="utf-8")
    rc, row = run(compiler, source)
    expected = [("E010", 3, 10, BRACED_HINT), ("E010", 5, 10, BRACED_HINT)]
    if rc != 1 or diagnostic_signature(row) != expected:
        raise AssertionError((compiler, row))
    source.write_text(CALLBACK.replace(":\n  return -1", " { return -1 }").replace(
        ":\n  return 1", ": return 1"), encoding="utf-8")
    rc, row = run(compiler, source)
    if rc != 0 or not row["ok"]:
        raise AssertionError((compiler, row))

    # Join both values without moving a trailing comment or the sibling branch.
    head = "call(f Fn(int) int) int: f(1)\nprobe() int: call(|n| {\n"
    body = " if n < 0:\n  -1 // β\n else:\n  1\n"
    raw = (head + body + "})\n").replace("\n", "\r\n").encode()
    source.write_bytes(raw)
    rc, row = run(compiler, source, "--fix", "--dry-run")
    edits = []
    for line, token in ((3, b"-1"), (5, b"1\r")):
        at = raw.index(b":\r\n  " + token) + 1
        edits.append({"line": line, "p": [at, at + 4], "old": "\r\n  ", "new": " "})
    if rc != 1 or [e.get("fix") for e in row["errors"]] != edits or source.read_bytes() != raw:
        raise AssertionError(("literal branches", compiler, row))
    rc, row = run(compiler, source, "--fix", "--atomic")
    if rc or row.get("fixed") != 2 or source.read_bytes() != raw.replace(b":\r\n  ", b": "):
        raise AssertionError((compiler, row))
    # A later expression can discard the selected value or extend the last arm.
    for branch in (
        " if n < 0:\n  7\n 0", " if n < 0:\n  7\n else return 0",
        " if n < 0:\n  7\n else { 9 }\n 8", " if n < 0:\n  7\n else:\n  9\n -1",
        " if n < 0: if n == 1: 0\n else:\n  7", " if n < 0: 0\nelse:\n  7",
        " if n < 0: 0\n else\n if n != 3:\n  7\n else:\n  2",
        " if n < 0:\n  7\n else: // keep\n  9",
    ):
        source.write_text(head + branch + "\n})\n", encoding="utf-8")
        rc, row = run(compiler, source, "--fix", "--dry-run")
        if rc != 1 or row.get("edits") or any("fix" in e for e in row["errors"]):
            raise AssertionError((compiler, branch, row))


def check_braced_loop(compiler: Path, source: Path):
    head = "call(f Fn(int) int) int: f(1)\nuse_value(n int): _=n\nstep(n int) int: n\n"
    for opening, closing, loop, code in (
        ("probe() int: call(|n| {", "})", "for i in 0..3", "E010"),
        ("probe(n int, dst *int, flag *bool, amount int) int {", "}", "while n > 1", "E016"),
    ):
        prefix = head + opening + "\n " + loop + ":"
        tail = "\n n\n" + closing + "\n"
        actions = ["use_value(step(n))", "n += step(n)", "n -= 1", "n += 10", "n -= 0x10"]
        if "dst" in opening:
            actions.extend(["*dst += step(n)", "*dst = amount", "*flag = true", "*flag = false"])
        for action in actions:
            raw = (prefix + "\n  " + action + tail).replace("\n", "\r\n").encode()
            source.write_bytes(raw)
            rc, row = run(compiler, source, "--fix", "--dry-run")
            at = raw.index(b":\r\n  ") + 1
            fix = {"line": 5, "p": [at, at + 4], "old": "\r\n  ", "new": " "}
            if rc != 1 or [(e["code"], e.get("fix")) for e in row["errors"]] != [(code, fix)]:
                raise AssertionError((compiler, loop, row))
            rc, row = run(compiler, source, "--fix", "--atomic")
            if rc or row.get("fixed") != 1 or source.read_bytes() != raw.replace(b":\r\n  ", b": "):
                raise AssertionError((compiler, loop, row))
        for body in (" // keep\n  step(n)", "\n  step(n)\n  step(n)", "\n  step(n", "\n  step(n) + 2",
                     "\n  n += step(n)\n  step(n)", "\n  n -= step(n) + 2", "\n  n +=\n   1"):
            source.write_text(prefix + body + tail, encoding="utf-8")
            rc, row = run(compiler, source, "--fix", "--dry-run")
            if rc != 1 or row.get("edits") or any("fix" in e for e in row["errors"]):
                raise AssertionError((compiler, body, row))


def check_braced_handler(compiler: Path, source: Path):
    for opening, closing, code in (("", "", "E016"), ("(", ")", "E010")):
        body = HANDLER.replace("@OPEN@", opening).replace("@CLOSE@", closing)
        primary = (code, 4, 8, BRACED_HINT)
        # Only the whitespace before a complete return belongs to the edit.
        simple = "  if ok:\n   return 7 // keep"
        raw = body.replace("@BODY@", simple).replace("fail bad", "fail bad // β").replace("\n", "\r\n").encode()
        source.write_bytes(raw)
        at = raw.index(b":\r\n   return") + 1
        edit = {"line": 4, "p": [at, at + 5], "old": "\r\n   ", "new": " "}
        rc, row = run(compiler, source, "--fix", "--dry-run")
        if rc != 1 or diagnostic_signature(row) != [primary] or row["errors"][0].get("fix") != edit or source.read_bytes() != raw:
            raise AssertionError((compiler, row))
        rc, row = run(compiler, source, "--fix")
        if rc or row.get("fixed") != 1 or source.read_bytes() != raw[:at] + b" " + raw[at + 5:]:
            raise AssertionError((compiler, row))
        for block in ("  if ok: // keep\n   return 7", "  if ok:\n   return 7\n   return 8"):
            source.write_text(body.replace("@BODY@", block), encoding="utf-8")
            rc, row = run(compiler, source)
            if rc != 1 or diagnostic_signature(row) != [primary] or "fix" in row["errors"][0]:
                raise AssertionError((compiler, block, row))
        cases = [
            (INDENTED, [primary]),
            (
                INDENTED.replace("  else", "  elif false:\n   8\n  else"),
                [primary, (code, 6, 13, BRACED_HINT)],
            ),
        ]
        if not opening:
            orphan = (
                "expected expression, found 'else' (use 'if c { ... } else { ... }' "
                "inside '{ ... }' or move into a helper fn)"
            )
            cases.extend((
                (
                    INDENTED.replace("  else", "  x = (?)\n  else"),
                    [primary, ("E010", 6, 8, "expected expression, found '?'"), ("E010", 7, 3, orphan)],
                ),
                # The first else belongs to the outer if after the hard newline.
                (
                    INDENTED.replace("if ok:", "if ok: if ok:") + "\n  else { 8 }",
                    [("E016", 4, 15, BRACED_HINT), ("E010", 7, 3, orphan)],
                ),
            ))
            # An unmatched opener must leave the aligned sibling's error visible.
            for opener in ("n = (0", "{"):
                cases.append((
                    f"  if ok:\n   {opener}\n  x = (?)",
                    [primary, ("E010", 6, 8, "expected expression, found '?'")],
                ))
            # A matching closer can align with the header and still belong to the body.
            for expr in ("(0\n  )", "values?[0\n  ]"):
                cases.append((f"  if ok:\n   n = {expr}\n  else {{ 9 }}", [primary]))
        for block, expected in cases:
            source.write_text(body.replace("@BODY@", block), encoding="utf-8")
            rc, row = run(compiler, source)
            if rc != 1 or diagnostic_signature(row) != expected:
                raise AssertionError((compiler, block, row))
        # An aligned closer may belong to a balanced nested expression.
        for inside in (
            "   _ = (\n  7\n  )",
            "   _ = (\n    if ok { 7 }\n  else { 8 }\n  )",
            "   _ = if ok {\n  7\n  } else { 8 }",
        ):
            rejected = f"  if ok:\n{inside}\n  else {{ 9 }}"
            repaired = f"  if ok {{\n{inside}\n  }} else {{ 9 }}"
            source.write_text(body.replace("@BODY@", rejected), encoding="utf-8")
            rc, row = run(compiler, source)
            if rc != 1 or diagnostic_signature(row) != [primary]:
                raise AssertionError((compiler, rejected, row))
            source.write_text(body.replace("@BODY@", repaired), encoding="utf-8")
            rc, row = run(compiler, source)
            if rc != 0 or not row["ok"]:
                raise AssertionError((compiler, repaired, row))
        source.write_text(body.replace("@BODY@", BRACED), encoding="utf-8")
        rc, row = run(compiler, source)
        if rc != 0 or not row["ok"]:
            raise AssertionError((compiler, row))


def check_braced_interpolation(compiler: Path, source: Path):
    wrapper = HANDLER.replace("choose(ok bool) uint:", "choose(ok bool) Buf uses alloc:")
    repaired = FSTR_BRANCHES.replace(")):", ")) {").replace(
        "  elif false:\n   8\n  else", "  } elif false {\n   8\n  } else"
    )
    for opening, closing, code in (("", "", "E016"), ("(", ")", "E010")):
        body = wrapper.replace("@OPEN@", 'f"{' + opening).replace("@CLOSE@", closing + '}"')
        expected = [(code, 4, 32, BRACED_HINT), (code, 7, 13, BRACED_HINT)]
        for eol in ("\n", "\r\n"):
            source.write_bytes(body.replace("@BODY@", FSTR_BRANCHES).replace("\n", eol).encode("utf-8"))
            rc, row = run(compiler, source)
            if rc != 1 or diagnostic_signature(row) != expected:
                raise AssertionError((compiler, code, eol, row))
            source.write_bytes(body.replace("@BODY@", repaired).replace("\n", eol).encode("utf-8"))
            rc, row = run(compiler, source)
            if rc != 0 or not row["ok"]:
                raise AssertionError((compiler, code, eol, row))


def check_enclosing_brace(compiler: Path, source: Path):
    source.write_text(ENCLOSING_BRACE, encoding="utf-8")
    rc, row = run(compiler, source)
    expected = [("E016", 4, 8, BRACED_HINT), ("E010", 7, 7, "expected expression, found '?'")]
    if rc != 1 or diagnostic_signature(row) != expected:
        raise AssertionError((compiler, row))


def check_untyped_empty_branch(compiler: Path, source: Path):
    hint = "empty '{}' is a record literal here. Put a single '{}' directly after the condition or 'else'"
    else_branch = (" if _=opt: return 2\n else@\n", 4)
    generic = "struct literal requires a struct type"
    controls = (
        (HEAD + " if _=opt { {} }\n" + TAIL, 2, 13, hint),
        (HEAD + " if _=opt:\n  ({})\n" + TAIL, 3, 4, hint),
        (HEAD + " {}\n" + TAIL, 2, 2, generic),
        (HEAD + " if _=opt:\n  {}\n  return 0\n" + TAIL, 3, 3, generic),
        ("choose(ok bool) uint:\n out=if ok:\n  {}\n else: 1\n out\n", 3, 3, generic),
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        for branch, line in (*BRANCHES, else_branch):
            body = HEAD + branch + TAIL
            source.write_text(body.replace("@", ":\n  {}"), encoding="utf-8")
            rc, row = run(compiler, source, *flags)
            if rc != 1 or diagnostic_signature(row) != [("E116", line, 3, hint)]:
                raise AssertionError((compiler, branch, flags, row))
            source.write_text(body.replace("@", " {}"), encoding="utf-8")
            rc, row = run(compiler, source, *flags)
            if rc != 0 or not row["ok"]:
                raise AssertionError((compiler, branch, flags, row))

        for body, line, col, msg in controls:
            source.write_text(body, encoding="utf-8")
            rc, row = run(compiler, source, *flags)
            if rc != 1 or diagnostic_signature(row) != [("E116", line, col, msg)]:
                raise AssertionError((compiler, body, flags, row))

        source.write_text("struct R: n uint\nselect(b bool) R:\n if b:\n  {}\n else: R{1}\n", encoding="utf-8")
        rc, row = run(compiler, source, *flags)
        if rc != 0 or not row["ok"]:
            raise AssertionError((compiler, flags, row))


def check_indented_arm(compiler: Path, source: Path):
    raw = (b'enum E: A,B,C\r\npick(e E) uint:\r\n\tmatch e:\r\n\t\t.A => 1\r\n'
           b'\t\t.B =>\r\n\t\t\tx=2\r\n\t\t\tx\r\n\t\t.C: 3\r\n')
    at = raw.rindex(b"=>")
    expected = [("E010", 5, 6, "use ':' before an indented match arm body")]
    edit = {"line": 5, "p": [at, at + 2], "old": "=>", "new": ":"}
    for flags in ((), ("--safety-cfg-cutover",)):
        source.write_bytes(raw)
        rc, row = run(compiler, source, *flags, "--fix", "--dry-run")
        if rc != 1 or diagnostic_signature(row) != expected or row["errors"][0].get("fix") != edit or source.read_bytes() != raw:
            raise AssertionError((compiler, flags, row))
        rc, row = run(compiler, source, *flags, "--fix")
        if rc or row.get("fixed") != 1 or source.read_bytes() != raw[:at] + b":" + raw[at + 2:]:
            raise AssertionError((compiler, flags, row))
        # An indented brace after a colon would start a record.
        braced = raw.replace(b"x=2\r\n\t\t\tx", b"/// Handle B\r\n\t\t\t{ return 2 }")
        source.write_bytes(braced)
        rc, row = run(compiler, source, *flags, "--fix")
        message = "put '{' on the same line as '=>' for a braced arm, or use ':' for an indented body"
        if rc != 1 or diagnostic_signature(row) != [("E010", 5, 6, message)] or "fix" in row["errors"][0] or source.read_bytes() != braced:
            raise AssertionError((compiler, flags, row))


def check_braced_calls(compiler: Path, source: Path):
    head = """import std/vec
make() Vec<uint>: vec.new<uint>()
read() uint!bad: fail bad
choose(ok bool) uint uses alloc:
 read() catch {
  bad: {
   if ok"""
    body = ":\n    use items=make()\n    items.push(1)"
    tail = "\n   return 7\n  }\n }\n"
    raw = (head + body + tail).replace("\n", "\r\n").encode()
    source.write_bytes(raw)
    a = raw.index(b":\r\n    use")
    b = raw.index(b"\r\n   return")
    new = b" {" + raw[a + 1:b] + b"\r\n   }"
    rc, row = run(compiler, source, "--fix", "--dry-run")
    edit = {"line": 7, "p": [a, b], "old": raw[a:b].decode(), "new": new.decode()}
    if rc != 1 or [e.get("fix") for e in row["errors"]] != [edit] or source.read_bytes() != raw:
        raise AssertionError((compiler, row))
    rc, row = run(compiler, source, "--fix", "--atomic")
    if rc or row.get("fixed") != 1 or source.read_bytes() != raw[:a] + new + raw[b:]:
        raise AssertionError((compiler, row))
    for block in (body.replace("    items", "     items"), body + "\n    .close()", body + " // keep"):
        source.write_text(head + block + tail, encoding="utf-8")
        rc, row = run(compiler, source, "--fix", "--dry-run")
        if rc != 1 or row.get("edits") or any("fix" in e for e in row["errors"]):
            raise AssertionError((compiler, block, row))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-empty-branch-") as tmp:
        source = Path(tmp) / "main.qq"
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            for branch, line in BRANCHES:
                body = HEAD + branch + TAIL
                source.write_text(body.replace("@", ": // Empty branch"), encoding="utf-8")
                rc, row = run(compiler, source)
                if rc != 1 or diagnostic_signature(row) != [("E016", line, 2, HINT)]:
                    raise AssertionError((compiler, branch, row))
                source.write_text(body.replace("@", " {}"), encoding="utf-8")
                rc, row = run(compiler, source)
                if rc != 0 or not row["ok"]:
                    raise AssertionError((compiler, branch, row))
            source.write_text(VALUE, encoding="utf-8")
            rc, row = run(compiler, source)
            if rc != 1 or diagnostic_signature(row) != [("E016", 3, 2, "expected indented block")]:
                raise AssertionError((compiler, row))
            check_braced_callback(compiler, source)
            check_braced_loop(compiler, source)
            check_braced_handler(compiler, source)
            check_braced_calls(compiler, source)
            check_braced_interpolation(compiler, source)
            check_enclosing_brace(compiler, source)
            check_untyped_empty_branch(compiler, source)
            check_indented_arm(compiler, source)
    print("Missing and indented statement branch diagnostics and repairs agree")


if __name__ == "__main__":
    main()
