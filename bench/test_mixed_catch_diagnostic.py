#!/usr/bin/env python3
"""Check guidance for invalid catch forms and valid delimiter uses."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
COMMON = """read0() uint!bad: fail bad
read_bool() bool!bad: fail bad
fallback(n uint) uint: n
fallback_bool(n bool) bool: n
take(x uint) uint: x
struct Row {x uint}
MASK = 1
FALSE = false
"""
WITH_PAYLOAD = "read() uint!end|bad(uint): fail bad(4)\n" + COMMON
MIXED = "read() catch end|bad(n)"
CONDITION = "read_bool() catch FALSE | fallback_bool(n)"
FALLBACK = "read0() catch MASK | fallback(n)"
TOP = "unexpected ':' at top level"
STMT = "unexpected ':' in statement"
EXPR = "expected expression, found ':'"
HINT = (
    " (if these are catch tags, use separate arms when only some bind a payload, "
    "as in 'catch { end: 0, bad(n): n }')"
)
CONSISTENT = "every grouped tag must bind the same payload name"
CATCH_ALL = " (put the catch-all last inside 'catch { tag: ..., _: ... }')"
CONTROL = f"""if_header(n bool) uint:
 if {CONDITION}: return 10
 20

while_header(n bool) uint:
 while {CONDITION}: return 10
 20

slice_bound(n,end uint) uint:
 nums=[0,1,2,3,4]
 nums[{FALLBACK}:end].len

format_suffix(n uint) bool uses alloc:
 use rendered = f"{{{FALLBACK}:x}}"
 rendered.as_str() == "1b"

read_chain(first bool) uint!one|two:
 if first: fail one
 fail two

grouped(first bool) uint: read_chain(first) catch {{one: 7, _: 9}}
nested() uint: read_chain(true) !one: read_chain(false) catch {{one: 7, _: 8}} !_: 9

main() uint uses alloc:
 if if_header(true)!=10 || if_header(false)!=20: return 1
 if while_header(true)!=10 || while_header(false)!=20: return 2
 if slice_bound(0,5)!=4 || slice_bound(2,5)!=2: return 3
 if !format_suffix(26): return 4
 if grouped(true)!=7 || grouped(false)!=9 || nested()!=8: return 5
 0
"""


def run(exe, path, *args):
    return subprocess.run(
        [str(exe), *args, path.name], cwd=path.parent,
        capture_output=True, text=True, timeout=25, check=False,
    )


def site(body, marker, code, msg):
    source = WITH_PAYLOAD + body
    at = source.index(marker, len(WITH_PAYLOAD))
    return code, 1 + source.count("\n", 0, at), at - source.rfind("\n", 0, at), msg


def check(compilers, path, body, expected):
    path.write_text(WITH_PAYLOAD + body + "\n", encoding="utf-8")
    for exe in compilers:
        result = run(exe, path, "check", "--json", "--no-cache")
        assert (result.returncode, result.stderr) == (1, ""), (exe, body, result)
        row = json.loads(result.stdout)
        actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
        assert not row["ok"] and actual == expected, (exe, body, actual, expected)


def tag_bang(compilers, path):
    hint = "omit '!' before an error tag inside 'catch'"
    body = "probe() uint:\n v=read() catch:\n  !bad(n): n\n  !_: 0\n v"
    check(compilers, path, body, [site(body, mark, "E010", hint) for mark in ("!bad", "!_")])
    before = path.read_bytes()
    after = before.replace(b"!bad(n)", b"bad(n)").replace(b"!_:", b"_:")
    for exe in compilers:
        path.write_bytes(before)
        result = run(exe, path, "check", "--no-cache", "--json", "--fix", "--atomic")
        if (result.returncode or result.stderr or json.loads(result.stdout) != {"ok": True, "fixed": 2}
                or path.read_bytes() != after):
            raise AssertionError((exe, result, path.read_bytes()))
        result = run(exe, path, "check", "--no-cache", "--json")
        if result.returncode or result.stderr or json.loads(result.stdout) != {"ok": True}:
            raise AssertionError((exe, result))
    body = "probe() uint: read() catch { end|!bad(n): n, !other: 0 }"
    check(compilers, path, body, [site(body, "!bad", "E010", hint), site(body, "bad(n)", "E116", CONSISTENT),
                                  site(body, "!other", "E010", hint)])


def early_return(compilers, path):
    hint = "write 'catch return' without braces or a colon, as in 'catch return 0'"
    prefix = "probe() uint:\n x=read() catch"
    for tail, marker in ((" { return 0 }", "{"), (": return 0", ": return"),
                         (" {\n  return 0\n }", "{"), (":\n  return 0", ":\n  return")):
        body = prefix + tail + "\n x"
        check(compilers, path, body, [site(body, marker, "E010", hint)])
    for tail in (" return 0", " { _: return 0 }", ":\n  _: return 0"):
        path.write_text(WITH_PAYLOAD + prefix + tail + "\n x\n", encoding="utf-8")
        for exe in compilers:
            result = run(exe, path, "check", "--json", "--no-cache")
            if result.returncode or result.stderr or json.loads(result.stdout) != {"ok": True}:
                raise AssertionError((exe, tail, result))


def loop_arm(compilers, path):
    # Both loop exits must stay inside the handler. Stop on the second iteration.
    source = """read() uint!bad: fail bad
probe() uint:
 n uint = 0
 while n < 3:
  n += 1
  stop = n == 2
  v = read() catch {
   bad:
    if stop: break
    continue // next
  }
  return v
 n
main(): assert(probe() == 2)
"""
    expected = source.replace("   bad:", "   bad: {").replace("// next", "// next\n   }")
    for exe in compilers:
        path.write_text(source, encoding="utf-8")
        applied = run(exe, path, "check", "--no-cache", "--json", "--fix", "--atomic")
        if applied.returncode or applied.stderr or path.read_text(encoding="utf-8") != expected:
            raise AssertionError(("loop catch edit", exe, applied))
        result = run(exe, path, "run", "-t", "interp")
        if result.returncode or result.stdout or result.stderr:
            raise AssertionError(("loop catch result", exe, result))
        for bad in ["if stop:\n     break", "if stop: break 1", "if stop: return"]:
            path.write_text(source.replace("if stop: break", bad), encoding="utf-8")
            checked = run(exe, path, "check", "--no-cache", "--json")
            errors = json.loads(checked.stdout).get("errors", [])
            if not errors or any("fix" in e for e in errors):
                raise AssertionError(("ambiguous loop arm", exe, bad, checked))


def braced_layout(compilers, path):
    prefix = """import std/io

read(x uint)!e1|e2:
 if x == 0: fail e1
 if x == 1: fail e2

main() uses io:
"""
    indented = '  e1:\n   io.eprintln("e1")\n  e2:\n   io.eprintln("e2")\n'
    fixed = '  e1: {\n   io.eprintln("e1")\n  }\n  e2: { io.eprintln("e2") }\n'
    hint = "inside a braced catch, write 'tag: { ... }' for a multi-line arm"
    cases = [
        (" read(0) catch:\n" + indented, []),
        (' read(0) catch {\n  e1:\n  e2: io.eprintln("e2")\n }\n', [
            ("E016", 10, 3, "expected indented block (indented ':' blocks are not allowed inside "
                           "'{ ... }', use '{ ... }' or move into a helper fn)"),
        ]),
        (' read(0) catch {\n  e1:\n   io.eprintln("e1")\n   io.eprintln("still e1")\n'
         '  e2(): io.eprintln("e2")\n }\n', [
             ("E016", 9, 5, hint),
             ("E010", 12, 5, "omit '()' to ignore the payload, or write '(name)' to bind it"),
         ]),
    ]
    for left, right, code in (("", "", "E016"), ("(", ")", "E010")):
        open_ = f" {left}read(0) catch {{\n"
        close = f" }}{right}\n"
        cases.append((open_ + indented + close, [(code, 9, 5, hint), (code, 11, 5, hint)]))
        cases.append((open_ + fixed + close, []))
        # Keep both arms independent, including their comments and original line endings.
        head = "read(n uint) uint!e1|e2: fail e1\nprobe() uint:\n x uint = 0\n v ="
        arms = "\te1: // α\n\t\tx = 1\n\t\t0 // π\n\te2:\n\t\tx = 2\n\t\t3\n"
        source = (head + open_ + arms + f"}}{right}\n x + v\n").replace("\n", "\r\n").encode()
        expected = source.replace(b"\te1:", b"\te1: {").replace(b"\te2:", b"\te2: {")
        expected = expected.replace(b"\te2:", b"\t}\r\n\te2:").replace(b"3\r\n}", b"3\r\n\t}\r\n}")
        for exe in compilers:
            path.write_bytes(source)
            dry = run(exe, path, "check", "--no-cache", "--json", "--fix", "--dry-run")
            row = json.loads(dry.stdout)
            if (dry.returncode != 1 or dry.stderr or path.read_bytes() != source or
                    [e["code"] for e in row.get("errors", [])] != [code, code] or row.get("fixed") != 2):
                raise AssertionError(("braced catch edits", exe, row))
            replay = source
            for edit in row["edits"]:
                lo, hi = edit["p"]
                replay = replay[:lo] + edit["s"].encode() + replay[hi:]
            applied = run(exe, path, "check", "--no-cache", "--json", "--fix", "--atomic")
            if applied.returncode or applied.stderr or replay != expected or path.read_bytes() != expected:
                raise AssertionError((exe, replay, applied))
            # A leading minus can extend the previous statement in a parenthesized handler.
            start = "\te1:\n\t\tx = 1\n"
            incomplete = ("", "\t\t-1\n", "\t0\n", "\t\t1\n\te2(): 0\n", "\t\tif true:\n\t\t\t0\n")
            for body in [start + tail for tail in incomplete] + ["\te1 |\n\te2:\n\t\t0\n"]:
                path.write_text(head + open_ + body + "}" + right + "\n x + v\n", encoding="utf-8")
                result = run(exe, path, "check", "--no-cache", "--json")
                errors = json.loads(result.stdout).get("errors", [])
                if not any(e["code"] == code for e in errors) or any("fix" in e for e in errors):
                    raise AssertionError((exe, body, result))
            # Only join a complete update if the following value is back at arm indentation.
            guard = "\te1:\n\t\tif x == 0:\n\t\t\tx += 1\n\t\t0\n"
            raw = head + open_ + guard + "\te2: 1\n}" + right + "\n x + v\n"
            target = raw.replace("e1:\n", "e1: {\n").replace("0:\n\t\t\tx", "0: x").replace("\te2:", "\t}\n\te2:")
            if left:
                raw, target = (s.replace(" x uint = 0", " x uint = 0\n ptr = &x").replace("x +=", "*ptr +=")
                               for s in (raw, target))
            path.write_bytes(raw.encode())
            fixed_guard = run(exe, path, "check", "--no-cache", "--json", "--fix", "--atomic")
            if fixed_guard.returncode or path.read_bytes() != target.encode():
                raise AssertionError((exe, fixed_guard, path.read_bytes()))
            for extra in ("\n\t\t\tx -= 1", " + 1", "\n\t\t\t+ 1"):
                path.write_text(raw.replace("+= 1", "+= 1" + extra), encoding="utf-8")
                dry = run(exe, path, "check", "--no-cache", "--json", "--fix", "--dry-run")
                if dry.returncode != 1 or json.loads(dry.stdout).get("edits"):
                    raise AssertionError((exe, extra, dry))
        # Keep the trailing value in the first handler, but leave the malformed sibling visible.
        cases.append((open_ + '  e1:\n   io.eprintln("e1")\n   0\n  e2(): io.eprintln("e2")\n' + close, [
            (code, 9, 5, hint),
            ("E010", 12, 5, "omit '()' to ignore the payload, or write '(name)' to bind it"),
        ]))
        # A call and a payload binding start alike. Keep the next arm's own error.
        body = f"""probe() uint:
 row = Row{{0}}
 data = [1,2]
 {left}read() catch {{
  end:
   row = Row{{1}}
   row.x = 2
   data[0] += row.x
   take(data[0])
   row.x
  bad(): 0
 }}{right}"""
        check(compilers, path, body, [
            site(body, ":\n   row", code, hint),
            site(body, "(): 0", "E010", "omit '()' to ignore the payload, or write '(name)' to bind it"),
        ])
    # Keep expression delimiters inside the handler and report the next malformed tag separately.
    for stmt in ('io.eprintln("text"[0..2])', 'v = 1 | 2', 'read(1) catch { _: return }',
                 'match true {true: return, false: return}'):
        cases.append((' read(0) catch {\n  e1:\n   ' + stmt + '\n   return\n  e2(): return\n }\n', [
            ("E016", 9, 5, hint),
            ("E010", 12, 5, "omit '()' to ignore the payload, or write '(name)' to bind it"),
        ]))
    arm = '  bad(msg):\n   io.eprintln(msg)\n   return 1'
    sample = 'import std/io\nread() int!bad(str): fail bad("x")\nmain() int uses io:\n return read() catch {\n'
    for exe in compilers:
        path.write_text(sample + arm + "\n }\n", encoding="utf-8")
        fixed = run(exe, path, "check", "--no-cache", "--json", "--fix", "--atomic")
        expected = sample + arm.replace("bad(msg):", "bad(msg): {") + "\n  }\n }\n"
        if fixed.returncode or fixed.stderr or path.read_text(encoding="utf-8") != expected:
            raise AssertionError((exe, fixed))
    for body, expected in cases:
        path.write_text(prefix + body, encoding="utf-8")
        for exe in compilers:
            for flags in ((), ("--safety-cfg-cutover",)):
                result = run(exe, path, "check", "--json", "--no-cache", *flags)
                if (result.returncode, result.stderr) != (bool(expected), ""):
                    raise AssertionError((exe, flags, body, result))
                row = json.loads(result.stdout)
                actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in row.get("errors", [])]
                if row["ok"] != (not expected) or actual != expected:
                    raise AssertionError((exe, flags, body, actual, expected))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = args.qqc.resolve(), args.qq.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq-mixed-catch-") as raw:
        path = Path(raw) / "main.qq"
        cases = (
            (f"probe() uint: {MIXED}: n", "E012", TOP),
            (f"probe() uint:\n value={MIXED}: n\n value", "E010", STMT),
            (f"probe() uint {{ {MIXED}: n }}", "E010", EXPR),
            (f"probe() uint: take(x={MIXED}: n)", "E010", EXPR),
            (f"probe() uint: [{MIXED}: n].len", "E010", EXPR),
            (f"probe() Row: Row{{x={MIXED}: n}}", "E010", EXPR),
            ("probe() uint: read() catch end|other|bad(n)|last: n", "E012", TOP),
        )
        for body, code, message in cases:
            check(compilers, path, body, [site(body, ": n", code, message + HINT)])

        body = f"probe() uint:\n a={MIXED}: n\n b=read() catch end|bad(m): m\n a + b"
        check(compilers, path, body, [
            site(body, ": n", "E010", STMT + HINT),
            site(body, ": m", "E010", STMT + HINT),
        ])

        for body, delimiter in (
            (f"probe() uint: ({MIXED}: n)", ")"),
            (f"probe() ?uint: [0,1]?[{MIXED}: n]", "]"),
        ):
            check(compilers, path, body, [
                site(body, ": n", "E010", f"expected `{delimiter}`, found ':'"),
                site(body, ": n", "E012", TOP + HINT),
            ])

        # An ordinary missing parenthesis must keep its delimiter diagnostic.
        body = f"probe(n,end uint) uint: [0,1,2][({FALLBACK}:end].len"
        check(compilers, path, body, [site(body, ":end]", "E010", "expected `)`, found ':'")])
        for body, marker, code, message in (
            ("probe() uint: read() catch {end|bad(n): n}", "bad(n)", "E116", CONSISTENT),
            ("probe() uint: read() catch bad(n)|end: n", "end:", "E116", CONSISTENT),
            ("probe() uint: read() catch end|other: n", ": n", "E012", TOP),
            ("probe() uint: read() catch end|take(a,b): n", ": n", "E012", TOP),
            ("probe(n uint) uint: MASK | fallback(n): n", ": n", "E012", TOP),
        ):
            check(compilers, path, body, [site(body, marker, code, message)])

        bang = "unexpected '!' in statement"
        body = "probe() uint:\n value=read() catch {end: if true {7} else {8}} !_: 9\n value"
        check(compilers, path, body, [site(body, "!_:", "E010", bang + CATCH_ALL)])
        body = "probe() uint:\n if true { _=read() catch {end: 7, _: 8} } !_: 9\n 0"
        check(compilers, path, body, [site(body, "!_:", "E010", bang)])

        split = "probe() uint: read() catch {end: 0,bad(n): n}\n"
        for source in (WITH_PAYLOAD + split, COMMON + CONTROL):
            path.write_text(source, encoding="utf-8")
            for exe in compilers:
                result = run(exe, path, "check", "--json", "--no-cache")
                assert (result.returncode, result.stderr) == (0, ""), (exe, result)
                assert json.loads(result.stdout) == {"ok": True}, (exe, result)
        for exe in compilers:
            result = run(exe, path, "run", "-t", "interp")
            assert (result.returncode, result.stdout, result.stderr) == (0, "", ""), (exe, result)
        loop_arm(compilers, path)
        braced_layout(compilers, path)
        early_return(compilers, path)
        tag_bang(compilers, path)
    print("PASS mixed catch diagnostic and delimiter controls in both compilers")


if __name__ == "__main__":
    main()
