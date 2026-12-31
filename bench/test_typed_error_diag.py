#!/usr/bin/env python3
"""Check payload-aware E112 diagnostics with both compiler frontends."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
TIP = "propagate with '?' or handle with 'catch'"
HANDLE = "Use 'catch' here. The caller's declared error set does not cover every tag and payload type"
DECLARED_CALLERS = (
    ("other", "read() catch { bad: 0 }", False),
    ("bad(byte)", "read() catch { bad: 0 }", False),
    ("bad(uint)", "read()?", True),
)
CASES = (
    (
        "typed",
        "read() uint!bad(uint): fail bad(7)\nmain() uint: read()\n",
        f"unhandled error(s) 'bad(uint)': {TIP}",
        2,
        True,
    ),
    (
        "bare",
        "read() uint!bad: fail bad\nmain() uint: read()\n",
        f"unhandled error(s) 'bad': {TIP}",
        2,
        True,
    ),
    (
        "mixed",
        "read() uint!z(byte)|a(uint)|missing: fail z(byte(2))\n"
        "main() uint: read()\n",
        f"unhandled error(s) 'a(uint)|missing|z(byte)': {TIP}",
        2,
        True,
    ),
    (
        "local_alias",
        "type Read=z(byte)|a(uint)|missing\n"
        "read() uint!Read: fail z(byte(2))\nmain() uint: read()\n",
        f"unhandled error(s) 'a(uint)|missing|z(byte)': {TIP}",
        3,
        True,
    ),
    (
        "imported_alias",
        "import dep\nmain() uint: dep.read()\n",
        f"unhandled error(s) 'a(uint)|missing|z(byte)': {TIP}",
        2,
        True,
    ),
    (
        "optional_guard",
        "read() ?uint!bad(uint): fail bad(7)\n"
        "main() uint:\n v=read() else return 3\n v\n",
        f"unhandled error(s) 'bad(uint)': {TIP}",
        3,
        True,
    ),
    (
        "defer",
        "read() uint!bad(uint): fail bad(7)\n"
        "main() uint:\n defer {\n  v=read()\n }\n 0\n",
        "unhandled error(s) 'bad(uint)'. Use 'catch' here. "
        "A 'defer' block cannot propagate errors",
        4,
        False,
    ),
)


def check(exe, case, settings, *flags):
    return subprocess.run(
        [exe, "check", "--json", *flags, str(case)],
        cwd=case.parent,
        env=settings,
        check=False,
        text=True,
        capture_output=True,
        timeout=20,
    )


def run(exe, case, settings, *flags):
    result = check(exe, case, settings, *flags)
    if result.returncode != 1 or result.stderr:
        raise AssertionError((exe, result))
    row = json.loads(result.stdout)
    if row['ok'] or len(row['errors']) != 1:
        raise AssertionError((exe, row))
    error, = row["errors"]
    if "--fix" in flags:
        if bool(row.get('edits')) != bool(error.get('fix')):
            raise AssertionError((exe, row))
    return error["code"], error["line"], error["msg"], error.get("fix")


def check_declared_caller(exe, path, settings, flags):
    for allowed, repair, has_fix in DECLARED_CALLERS:
        header = f"read() uint!bad(uint): fail bad(7)\naction() uint!{allowed}: "
        source = header + "read()\n"
        path.write_text(source, encoding="utf-8")
        msg = f"unhandled error(s) 'bad(uint)': {TIP}" if has_fix else f"unhandled error(s) 'bad(uint)'. {HANDLE}"
        code, line, actual, fix = run(exe, path, settings, *flags, "--fix", "--dry-run")
        if (code, line, actual) != ('E112', 2, msg):
            raise AssertionError((exe, allowed, actual))
        if bool(fix) != has_fix:
            raise AssertionError((exe, allowed, fix))
        if fix:
            lo, hi = fix["p"]
            if source[lo:hi] != fix['old'] or fix['new'] != repair:
                raise AssertionError((exe, allowed, fix))
            source = source[:lo] + fix["new"] + source[hi:]
        else:
            source = header + repair + "\n"
        path.write_text(source, encoding="utf-8")
        result = check(exe, path, settings, *flags)
        if result.returncode != 0 or result.stderr:
            raise AssertionError((exe, allowed, result))


CALLBACK_REPAIRS = (
    ("scoped excluded tag", "action():\n cb Fn() uint!other = || CALL\n _=cb", "bad", "contract"),
    ("raw argument", "apply(cb fn() uint!other) uint!other: cb()?\n"
     "action() uint!other: apply(|| CALL)?", "bad", "contract"),
    ("owned excluded tag", "action() uses alloc:\n cb OwnedFn() uint!other = move || { CALL }\n _=cb", "bad", "contract"),
    ("payload mismatch", "action():\n cb Fn() uint!bad = || CALL\n _=cb", "bad(uint)", "contract"),
    ("inferred raw", "action():\n cb = || CALL\n _=cb", "bad", "infallible"),
    ("inferred scoped", "action(n uint):\n cb = || { _=n; CALL }\n _=cb", "bad", "infallible"),
    ("infallible owned", "action() uses alloc:\n cb OwnedFn() uint = move || { CALL }\n _=cb", "bad", "infallible"),
    ("scoped alias", "type ReadError = bad|extra\naction()!other:\n"
     " cb Fn() uint!ReadError = || CALL\n _=cb", "bad", ""),
    ("raw compatible", "action()!other:\n cb fn() uint!bad = || CALL\n _=cb", "bad", ""),
    ("owned compatible", "action()!other uses alloc:\n cb OwnedFn() uint!bad = move || { CALL }\n _=cb", "bad", ""),
    ("inferred owned", "action()!other uses alloc:\n cb = move || { CALL }\n _=cb", "bad", ""),
    ("nested callback", "action()!bad:\n outer Fn() uint!bad = || {\n"
     "  inner Fn() uint!other = || CALL\n  inner() catch {other: 0}\n }\n _=outer", "bad", "contract"),
)


INFERRED_REPAIRS = (
    ("earlier inferred payload", "action(flag bool) uint:\n if flag: fail bad(byte(1))\n CALL", "bad(uint)", "payload"),
    ("later inferred bare tag", "action(flag bool) uint:\n value = CALL\n if flag: fail bad\n value", "bad(uint)", "payload"),
    ("inferred owned propagation", "other() uint!bad(byte): fail bad(byte(1))\n"
     "action(flag bool) uses alloc:\n cb = move || {\n  if flag: return other()?\n  CALL\n }\n _=cb", "bad(uint)", "payload"),
    ("compatible inferred payload", "action(flag bool) uint:\n if flag: fail bad(uint(1))\n CALL", "bad(uint)", ""),
    ("new inferred tag", "action(flag bool) uint:\n if flag: fail other(byte(1))\n CALL", "bad(uint)", ""),
)


def check_propagation_repairs(compilers, path, settings, flags):
    reasons = {
        "contract": "The callback's error set does not cover every tag and payload type",
        "infallible": "This callback cannot propagate errors",
        "payload": "This body uses the same error tag with an incompatible payload",
    }
    for name, body, tag, reason in CALLBACK_REPAIRS + INFERRED_REPAIRS:
        statement = "bad(7)" if tag == "bad(uint)" else "bad"
        template = f"read() uint!{tag}: fail {statement}\n{body}\n"
        call = template.index("CALL")
        source = template.replace("CALL", "read()")
        path.write_text(source, encoding="utf-8")
        a, b = [check(exe, path, settings, *flags, "--fix", "--dry-run") for exe in compilers]
        if not a.returncode == b.returncode == 1 or (a.stderr or b.stderr):
            raise AssertionError((name, a, b))
        row = json.loads(a.stdout)
        if row != json.loads(b.stdout):
            raise AssertionError((name, a, b))
        error, = row["errors"]
        if (error['code'], error['line']) != ('E112', source.count('\n', 0, call) + 1):
            raise AssertionError((name, error))
        message = f"unhandled error(s) '{tag}'"
        if reason:
            if error['msg'] != f"{message}. Use 'catch' here. {reasons[reason]}":
                raise AssertionError((name, error))
            if error.get('fix') or row.get('edits'):
                raise AssertionError((name, row))
            if reason == "payload":
                path.write_text(template.replace("CALL", "read()?"), encoding="utf-8")
                for exe in compilers:
                    if run(exe, path, settings, *flags)[0] != 'E116':
                        raise AssertionError((name, exe))
            repaired = template.replace("CALL", "read() catch {bad: 0}")
        else:
            if error['msg'] != f'{message}: {TIP}' or not row['edits']:
                raise AssertionError((name, row))
            fix = error["fix"]
            lo, hi = fix["p"]
            if lo != call or not source[lo:hi] == fix['old'] == 'read()' or fix['new'] != 'read()?':
                raise AssertionError((name, fix))
            repaired = source[:lo] + fix["new"] + source[hi:]
        path.write_text(repaired, encoding="utf-8")
        for exe in compilers:
            result = check(exe, path, settings, *flags)
            if result.returncode != 0 or result.stderr:
                raise AssertionError((name, exe, result))


NOMINAL_REPAIRS = (
    ("action() uint!bad(Detail): CALL", 3, "The caller's declared error set does not cover every tag and payload type"),
    ("action(flag bool) uint:\n if flag: fail bad(Detail{1})\n CALL", 5,
     "This body uses the same error tag with an incompatible payload"),
    ("action():\n cb Fn() uint!bad(Detail) = || CALL\n _=cb", 4,
     "The callback's error set does not cover every tag and payload type"),
    ("action() uses alloc:\n cb OwnedFn() uint!bad(Detail) = move || { CALL }\n _=cb", 4,
     "The callback's error set does not cover every tag and payload type"),
    ("action() uint!bad(dep.Detail): CALL", 3, ""),
)


def check_nominal_payload(exe, path, settings, flags):
    for body, line, reason in NOMINAL_REPAIRS:
        template = f"import dep\nstruct Detail: value uint\n{body}\n"
        source = template.replace("CALL", "dep.read()")
        path.write_text(source, encoding="utf-8")
        code, actual_line, message, fix = run(exe, path, settings, *flags, "--fix", "--dry-run")
        expected = "unhandled error(s) 'bad(Detail)'"
        if reason:
            expected += f". Use 'catch' here. {reason}. 'bad(dep.Detail)' conflicts with 'bad(nominal.Detail)'"
            if fix:
                raise AssertionError((exe, body, fix))
            path.write_text(template.replace("CALL", "dep.read()?"), encoding="utf-8")
            if run(exe, path, settings, *flags)[0] != "E116":
                raise AssertionError((exe, body))
            repaired = template.replace("CALL", "dep.read() catch {bad: 0}")
        else:
            expected += f": {TIP}"
            if not fix:
                raise AssertionError((exe, body))
            lo, hi = fix["p"]
            if source[lo:hi] != "dep.read()" or fix["old"] != "dep.read()" or fix["new"] != "dep.read()?":
                raise AssertionError((exe, fix))
            repaired = source[:lo] + fix["new"] + source[hi:]
        if (code, actual_line, message) != ("E112", line, expected):
            raise AssertionError((exe, body, message))
        path.write_text(repaired, encoding="utf-8")
        result = check(exe, path, settings, *flags)
        if result.returncode != 0 or result.stderr:
            raise AssertionError((exe, body, result))


NOMINAL_TAG_ORDER = (
    ("read_first", "absent|bad(Detail)", "absent|bad", True),
    ("read_last", "bad(Detail)|zabsent", "bad|zabsent", True),
    ("read_absent", "absent", "absent", False),
)


def check_nominal_tag_order(exe, path, settings, flags):
    for name, tags, handler, conflict in NOMINAL_TAG_ORDER:
        source = f"import dep\nstruct Detail: value uint\naction() uint!bad(Detail): dep.{name}()"
        path.write_text(source + "\n", encoding="utf-8")
        code, line, message, fix = run(exe, path, settings, *flags, "--fix", "--dry-run")
        expected = f"unhandled error(s) '{tags}'. Use 'catch' here. "
        expected += "The caller's declared error set does not cover every tag and payload type"
        if conflict:
            expected += ". 'bad(dep.Detail)' conflicts with 'bad(nominal.Detail)'"
        if (code, line, message, fix) != ('E112', 3, expected, None):
            raise AssertionError((exe, name, message, fix))
        path.write_text(source + f" catch {{{handler}: 0}}\n", encoding="utf-8")
        result = check(exe, path, settings, *flags)
        if result.returncode != 0 or result.stderr:
            raise AssertionError((exe, name, result))


PAIR = "a() uint!bad(byte): fail bad(byte(1))\nb() uint!bad(uint): fail bad(2)\n"
REPEATED = PAIR + "f() uint:\n x = a()\n x + b() + a()\n"
GENERIC = ("a<T>(v T) uint!bad(T): fail bad(v)\nb() uint!bad(uint): fail bad(2)\n"
           "f<T>(v T) uint:\n x = a(v)\n x + b()\n")
LATE = GENERIC + ("struct Box<T>: value T\nBox<T>.close(): _=f(self.value)\n"
                  "g() uint:\n box=Box<byte>{byte(1)}\n f(uint(1))\n")
COMPETING = (
    (REPEATED, "bad(byte)", 3),
    (PAIR.replace("bad(byte): fail bad(byte(1))", "bad: fail bad") + "f() uint:\n x = b()\n x + a()\n", "bad", 2),
    (GENERIC + "g() uint: f(uint(1)) + f(byte(1))\n", "bad(byte)", 2),
    (LATE, "bad(byte)", 2),
    (PAIR + "struct Reader: n uint\nReader.read() uint: a()\ng(r Reader) uint: r.read()? + b()\n", "bad(byte)", 2),
)
COMPATIBLE = (
    "f() uint: a()@ + a()@\ng() uint: b()@\n",
    "f() uint: a()@\ng() uint!bad(byte): f()?\n",
    "c() uint!other: fail other\nf() uint: a()@ + c()?\ng() uint: (f() catch {bad: 0}?) + b()@\n",
)


def check_competing_edits(exe, path, settings, flags):
    for source, first, sites in COMPETING:
        path.write_text(source, encoding="utf-8")
        for mode in (("--dry-run",), (), ("--atomic",)):
            result = check(exe, path, settings, *flags, "--fix", *mode)
            data = json.loads(result.stdout)
            errors = data["errors"]
            pending = "--safety-cfg-cutover" in flags and source == LATE

            def explains(e):
                msg = e["msg"]
                if pending:
                    return "A generic 'close' may call another specialization" in msg and "conflicts" not in msg
                return ("Use 'catch' on at least one call" in msg
                        and f"'{first}'" in msg and "'bad(uint)'" in msg)

            if (result.returncode != 1 or result.stderr or data.get("edits") or data.get("fixed")
                    or path.read_text(encoding="utf-8") != source
                    or {e["line"] for e in errors} != {4, 5}
                    or len({(e["line"], e["col"]) for e in errors}) != sites
                    or any(e["code"] != "E112" or "fix" in e or not explains(e)
                           for e in errors)):
                raise AssertionError(("competing edits", exe, source, result))
    source = REPEATED + 'later() uint: "x"\n'
    path.write_text(source, encoding="utf-8")
    result = subprocess.run([exe, "check", *flags, str(path)], cwd=path.parent, env=settings,
                            capture_output=True, text=True, timeout=20)
    human = result.stdout + result.stderr
    errors = [line.split("error[")[1][:4] for line in human.splitlines() if "error[" in line]
    if result.returncode != 1 or errors != ["E112", "E112", "E112", "E116"] or TIP in human:
        raise AssertionError(("competing edit order", exe, result))
    # A closed downstream caller must not acquire a new public error.
    source = PAIR + "f() uint: a()\ng() uint!other: f()?\n"
    path.write_text(source, encoding="utf-8")
    code, line, msg, fix = run(exe, path, settings, *flags, "--fix")
    if (code, line, fix) != ("E112", 3, None) or "A caller cannot propagate this error" not in msg or path.read_text(encoding="utf-8") != source:
        raise AssertionError(("closed caller", exe, msg, fix))
    # A rejected edit on f() cannot carry the proposed error from a() to h().
    for first in (True, False):
        f = "f() uint: a() + c()?\n"
        g = "g() uint: f()\n"
        source = PAIR + "c() uint!other: fail other\n" + (f + g if first else g + f) + "h() uint!stop: g()?\n"
        path.write_text(source, encoding="utf-8")
        result = check(exe, path, settings, *flags, "--fix")
        expected = source.replace("a() +", "a()? +")
        if result.returncode != 1 or result.stderr or path.read_text(encoding="utf-8") != expected:
            raise AssertionError(("rejected forwarding", exe, result))
    for body in COMPATIBLE:
        path.write_text(PAIR + body.replace("@", ""), encoding="utf-8")
        result = check(exe, path, settings, *flags, "--fix")
        if result.returncode or result.stderr or path.read_text(encoding="utf-8") != PAIR + body.replace("@", "?"):
            raise AssertionError(("compatible edits", exe, result))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = (args.qqc.resolve(), args.qq.resolve())
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq_typed_e112_") as temp:
        root = Path(temp)
        for name, source, expected, line, has_fix in CASES:
            case = root / name / "main.qq"
            case.parent.mkdir()
            if name == "imported_alias":
                (case.parent / "dep.qq").write_text(
                    "type Read=z(byte)|a(uint)|missing\n"
                    "read() uint!Read: fail z(byte(2))\n",
                    encoding="utf-8",
                )
            case.write_text(source, encoding="utf-8")
            expected_diag = ("E112", line, expected)
            for exe in compilers:
                code, actual_line, message, fix = run(exe, case, settings)
                if (code, actual_line, message) != expected_diag:
                    raise AssertionError((exe, name, message))
                if bool(fix) != has_fix:
                    raise AssertionError((exe, name, fix))
                if fix:
                    if fix['new'] != fix['old'] + '?':
                        raise AssertionError((exe, name, fix))
        path = root / "declared_caller.qq"
        (root / "dep.qq").write_text(
            "struct Detail: value uint\n"
            "read() uint!bad(Detail): fail bad(Detail{1})\n"
            "type First=absent|bad(Detail)\nread_first() uint!First: fail bad(Detail{1})\n"
            "type Last=bad(Detail)|zabsent\nread_last() uint!Last: fail bad(Detail{1})\n"
            "read_absent() uint!absent: fail absent\n",
            encoding="utf-8",
        )
        for flags in ((), ("--safety-cfg-cutover",)):
            for exe in compilers:
                check_declared_caller(exe, path, settings, flags)
                check_nominal_payload(exe, root / "nominal.qq", settings, flags)
                check_nominal_tag_order(exe, root / "nominal.qq", settings, flags)
                check_competing_edits(exe, root / "competing.qq", settings, flags)
            check_propagation_repairs(compilers, root / "propagation.qq", settings, flags)
    count = sum(map(len, (CASES, DECLARED_CALLERS, CALLBACK_REPAIRS, INFERRED_REPAIRS,
                          NOMINAL_REPAIRS, NOMINAL_TAG_ORDER, COMPETING, COMPATIBLE))) + 3
    print(f"PASS {count} E112 cases in both compilers")


if __name__ == "__main__":
    main()
