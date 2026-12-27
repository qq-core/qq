#!/usr/bin/env python3
"""Check callable error contracts, adapters and execution in both compilers."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

from test_queued_qq_fixtures import check as check_fixture

ROOT = Path(__file__).resolve().parents[1]
ABI = "error-aware invoke ABI"
CALLABLE_GATE = "open, empty or unresolved callback error sets are not yet supported in codegen/run"
PAYLOAD_GATE = "typed error payloads are not yet supported in codegen/run"

SIGNATURES = """type Read=retry|timeout(uint)
open(f OwnedFn() uint!) uses alloc: _=f
empty(f OwnedFn() uint!{}) uses alloc: _=f
typed(f OwnedFn() uint!Read) uses alloc: _=f
same_set(f OwnedFn() uint!timeout(uint)|retry) uses alloc: typed(f)
same_empty(f OwnedFn() uint!Read-timeout-retry) uses alloc: empty(f)
accept<T>(f OwnedFn() uint!timeout(T)) uses alloc: _=f
infer(f OwnedFn() uint!timeout(uint)) uses alloc: accept(f)
factory(f OwnedFn() uint!inner(uint)) (OwnedFn() uint!inner(uint))!outer(byte) uses alloc: f
callback(f fn() (OwnedFn() uint!inner(uint))): _=f
legacy() OwnedFn() uint!outer(byte): fail outer(1)
braced() OwnedFn() uint!{ fail outer }
"""

REJECTIONS = (
    ("cannot construct", ABI, "make() (OwnedFn() uint!timeout(uint)) uses alloc: move || { 1 }"),
    ("cannot construct in a surviving arm", ABI, """make(stop bool) (OwnedFn() uint!timeout(uint))!stop uses alloc:
 if stop: fail stop
 else: move || { 1 }"""),
    ("cannot invoke", ABI, "invoke(f OwnedFn() uint!timeout(uint)) uint uses alloc: f()"),
    ("open versus empty", "OwnedFn", "use_it(f OwnedFn() uint!{}) uses alloc: _=f\nfwd(f OwnedFn() uint!) uses alloc: use_it(f)"),
    ("different payload types", "OwnedFn",
     "use_it(f OwnedFn() uint!bad(byte)) uses alloc: _=f\nfwd(f OwnedFn() uint!bad(uint)) uses alloc: use_it(f)"),
)

BORROWED_REJECTIONS = (
    ("f(cb Fn() uint!bad): _=cb", ("E014", 1, 15, "unexpected '!' in parameter list")),
    ("_unused<T>(f Fn() uint!bad, x T): _=f", ("E014", 1, 23, "unexpected '!' in parameter list")),
    ("struct Wrap<T>: cb Fn() uint!bad, x T", ("E011", 1, 29, "expected field name, found '!'")),
)

PARSER_CONTROLS = (
    # The second > of a split token is still between the inner callable and !.
    "struct Box<T>: value T\nf() Box<OwnedFn() Box<uint>>!bad: fail bad\nmain(): return\n",
    # The first parse of <OwnedFn()!bad(uint) is abandoned as a generic application.
    "unused<T>(x T) bool:\n lo=0\n lo<OwnedFn()!bad(uint): 0\nmain(): return\n",
)


def run(exe, source, *args, status=0):
    out = subprocess.run(
        [str(exe), *args, source.name],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", TMPDIR=str(source.parent)),
        text=True,
        capture_output=True,
        timeout=25,
        check=False,
    )
    assert out.returncode == status, (exe, args, source.read_text(), out.returncode, out.stdout, out.stderr)
    return out


def check(exe, source):
    row = json.loads(run(exe, source, "check", "--json").stdout)
    assert row["ok"] is True, (exe, row)


def signatures(exe, source):
    check(exe, source)
    module, = json.loads(run(exe, source, "sigs", "--json", "--layout", "--no-deps").stdout)["modules"]
    fns = {fn["name"]: fn for fn in module["fns"]}
    callback = "OwnedFn() uint!inner(uint)"
    for name, label in {
        "open": "OwnedFn() uint!",
        "empty": "OwnedFn() uint!{}",
        "typed": "OwnedFn() uint!retry|timeout(uint)",
        "same_empty": "OwnedFn() uint!{}",
        "accept": "OwnedFn() uint!timeout(T)",
        "factory": callback,
        "callback": f"fn() ({callback})",
    }.items():
        assert fns[name]["params"][0]["ty"] == label, (exe, name, fns[name])
    assert fns["factory"]["ret"] == callback and fns["factory"]["err_payloads"] == {"outer": "byte"}, fns
    assert fns["legacy"]["ret"] == "OwnedFn() uint" and fns["legacy"]["err_payloads"] == {"outer": "byte"}, fns
    assert fns["braced"]["ret"] == "OwnedFn() uint" and fns["braced"]["errs"] == ["outer"], fns
    plain = run(exe, source, "sigs", "--no-deps").stdout
    factory = next(line for line in plain.splitlines() if line.startswith("factory("))
    assert f") ({callback})!outer(byte)" in factory, (exe, factory)


def alias_layout(compilers, source):
    source.write_text("""type Outer=nested(OwnedFn() uint!Inner)
struct Holder: cb OwnedFn() uint!Outer
const Width=Holder.size
type Inner=overflow([Width]byte)
struct Sized: raw [Width]byte
""", encoding="utf-8")
    for exe in compilers:
        check(exe, source)
        module, = json.loads(run(exe, source, "sigs", "--json", "--layout", "--no-deps").stdout)["modules"]
        aliases = {alias["name"]: alias["err_payloads"] for alias in module["err_aliases"]}
        records = {record["name"]: record for record in module["structs"]}
        nested = "OwnedFn() uint!overflow(byte[24])"
        assert aliases == {"Outer": {"nested": nested}, "Inner": {"overflow": "byte[24]"}}, (exe, aliases)
        assert records["Holder"]["size"] == records["Sized"]["size"] == 24, (exe, records)
        assert records["Holder"]["fields"][0]["ty"] == f"OwnedFn() uint!nested({nested})", (exe, records)
    source.write_text("""type Outer=nested(OwnedFn() uint!Inner)
type Inner=other(OwnedFn() uint!Outer)
""", encoding="utf-8")
    for exe in compilers:
        row = json.loads(run(exe, source, "check", "--json", status=1).stdout)
        errors = {(error["code"], error["line"]) for error in row["errors"]}
        assert errors == {("E117", 1), ("E117", 2)}, (exe, row)


def complexity_cases():
    callable_limit = "fallible OwnedFn type exceeds the type complexity limit"
    generic_limit = "monomorphization depth limit exceeded"
    for count in (509, 510):
        tags = "|".join(f"tag{i}" for i in range(count))
        yield f"accept(f OwnedFn() uint!{tags}) uses alloc: _=f\n", None if count == 509 else callable_limit

    depth = ["type Depth0=leaf(uint)"]
    depth.extend(f"type Depth{i}=step(OwnedFn() uint!Depth{i - 1})" for i in range(1, 63))
    for links in (61, 62):
        header = f"accept(f OwnedFn() uint!Depth{links}) uses alloc: _=f"
        yield "\n".join([*depth[:links + 1], header, ""]), None if links == 61 else callable_limit

    base = [*depth[:62], "struct Wrap<T>: item T", "struct Outer<T>: item T"]
    for ty, error in (
        ("Wrap<OwnedFn() uint!Depth61>", None),
        ("Outer<Wrap<OwnedFn() uint!Depth61>>", generic_limit),
    ):
        yield "\n".join([*base, f"accept(x {ty}) uses alloc: _=x", ""]), error


def type_limits(compilers, source):
    for program, message in complexity_cases():
        source.write_text(program, encoding="utf-8")
        for exe in compilers:
            if message is None:
                check(exe, source)
                continue
            row = json.loads(run(exe, source, "check", "--json", status=1).stdout)
            errors = [(error["code"], error["msg"]) for error in row["errors"]]
            assert errors == [("E020", message)], (exe, row)


def diagnostics(exe, source):
    row = json.loads(run(exe, source, "check", "--json", status=1).stdout)
    assert not row["ok"], (exe, row)
    return [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]


def rejections(compilers, source):
    for program, expected in BORROWED_REJECTIONS:
        source.write_text(program + "\nmain(): return\n", encoding="utf-8")
        for exe in compilers:
            errors = diagnostics(exe, source)
            assert errors == [expected], (exe, program, errors)
    for name, reason, program in REJECTIONS:
        source.write_text(program + "\n", encoding="utf-8")
        results = []
        for exe in compilers:
            errors = diagnostics(exe, source)
            assert len(errors) == 1 and errors[0][0] == "E116", (exe, name, errors)
            assert reason in errors[0][3], (exe, name, errors)
            results.append(errors)
        assert results[0] == results[1], (name, results)


def nominal_mismatches(compilers, source):
    for module in ("left", "right"):
        (source.parent / f"{module}.qq").write_text("struct Code: n uint\n", encoding="utf-8")
    imports = "import left\nimport right\n"
    expected = []
    declarations = []
    calls = []
    positions = (
        ("parameter", "OwnedFn({}) uint!bad"),
        ("result", "OwnedFn() {}!bad"),
        ("payload", "OwnedFn() uint!bad({})"),
    )
    for slot, pattern in positions:
        want, got = (pattern.format(f"{module}.Code") for module in ("left", "right"))
        declarations.append(f"take_{slot}(f {want}) uses alloc: _=f\n")
        call = f"send_{slot}(f {got}) uses alloc: take_{slot}(f)\n"
        calls.append(call)
        line = imports.count("\n") + len(positions) + len(calls)
        expected.append(("E116", line, call.rindex("f)") + 1,
                         f"argument 1 of 'take_{slot}' expects '{want}', got '{got}'"))
    source.write_text(imports + "".join(declarations + calls), encoding="utf-8")
    for exe in compilers:
        errors = diagnostics(exe, source)
        assert errors == expected, (exe, expected, errors)


def rejected_operand_diagnostics(compilers, source):
    abi_error = ("E116", 3, 2, f"fallible OwnedFn calls require an {ABI}")
    for program, operand_error in (
        ('''later() uint: 1
reject(cb OwnedFn(str,uint) uint!bad(byte), n uint) uint uses alloc mem:
 cb(f"{n}", later())
''', ("E116", 3, 5, "type mismatch: expected 'str', got 'Buf' (bind the buffer as b and pass b.as_str())")),
        ('''keep(cb OwnedFn(uint) uint!bad(byte)) (OwnedFn(uint) uint!bad(byte)) uses alloc: cb
reject(cb OwnedFn(uint) uint!bad(byte)) uint uses alloc:
 keep(cb)(true)
''', ("E116", 3, 11, "type mismatch: expected 'uint', got 'bool'")),
    ):
        source.write_text(program, encoding="utf-8")
        for exe in compilers:
            errors = diagnostics(exe, source)
            assert errors == [abi_error, operand_error], (exe, errors)


def run_closed(compilers, source):
    source.write_text("""struct Reader: next OwnedFn(uint) Row!missing|stale uses state
mut total=0
struct Row: a,b,c,d uint
Row.close() uses state: total+=d
read(r Reader, n uint) Row!stale|missing uses alloc state: r.next(n)?
exercise() uses alloc state panic:
 offset=4
 r=Reader{move |n| {
  if n==0: fail stale
  if n==1: fail missing
  Row{n,2,3,n+offset}
 }}
 a=r.next(0) catch { missing: Row{d=17}; stale: Row{d=7} }
 b=r.next(2) !_: Row{}
 c=read(r,1) catch { stale: Row{d=17}; missing: Row{d=5} }
 assert(a.d==7 && b.a==2 && b.d==6 && c.d==5)
main() uses alloc state panic:
 exercise()
 assert(total==18)
 f OwnedFn(uint) ?uint!bad|other=move |n| {
  if n==0: fail bad
  if n==1: return none
  n
 }
 a=f(0) !_: 8
 b=f(1) !_: 9
 assert((a ?? 0)==8 && b==none)
 g OwnedFn(uint)!bad=move |n| { if n==0: fail bad }
 calls=0
 g(0) !bad { calls+=1 }
 g(1) !bad { calls+=1 }
 assert(calls==1)
""", encoding="utf-8")
    for exe in compilers:
        for target in ("interp", "native"):
            run(exe, source, "run", "-t", target)
    for code, program in (
        ("E111", "invoke(f OwnedFn(uint) uint!) uses alloc: _=f<uint>(false)"),
        ("E116", "make() (OwnedFn() uint!bad) uses alloc: move || { if true: fail wrong; 1 }"),
        ("E112", "take(f OwnedFn() uint!bad) uint uses alloc: f()"),
        ("E104", "take(f OwnedFn() uint!bad) uint!other uses alloc: f()?"),
    ):
        source.write_text(program + "\n", encoding="utf-8")
        rows = [diagnostics(exe, source) for exe in compilers]
        assert rows[0] == rows[1] and [e[0] for e in rows[0]] == [code], (program, rows)


def committed_sites(compilers):
    fixture = "selfhost/tests/callable_sites.qq"
    expected = Counter([(fixture, "callable contracts keep only committed source sites")])
    for exe in compilers:
        check_fixture(exe, "native", False, (fixture,), expected)


def doc_gates(qq, source):
    for suffix, issue in (
        ("!missing", None),
        ("!", CALLABLE_GATE),
        ("!missing(uint)", PAYLOAD_GATE),
    ):
        source.write_text(f"""/// ```qq test
/// _unused<T>(f OwnedFn() uint{suffix}, x T) uses alloc: _=f
/// test "callable declaration": assert(true)
/// ```
anchor(): return
""", encoding="utf-8")
        result = run(qq, source, "test", "--doc", "--json", status=int(issue is not None))
        row = json.loads(result.stdout)
        case, = row["cases"]
        assert case["ok"] == (issue is None) and row["total"] == 1, (suffix, row)
        if issue:
            assert case["name"] == "<doc>" and issue.replace("codegen/run", "documentation tests") in result.stderr, (suffix, result)
        else:
            assert case["name"] == "callable declaration" and not result.stderr, (suffix, result)


def gates(compilers, source):
    for suffix, reason in (
        ("!", CALLABLE_GATE), ("!{}", CALLABLE_GATE), ("!Read-retry-timeout", CALLABLE_GATE),
        ("!unknown.Read|other", CALLABLE_GATE), ("!Read-unknown.Slow", CALLABLE_GATE),
        ("!timeout(uint)", PAYLOAD_GATE), ("!Status", PAYLOAD_GATE),
    ):
        aliases = "type Status=timeout(uint)" if suffix == "!Status" else "type Read=retry|timeout"
        source.write_text(f"""{aliases}
_unused<T>(f OwnedFn() uint{suffix}, x T) uses alloc: _=f
main(): return
test "infallible body": assert(true)
""", encoding="utf-8")
        for exe in compilers:
            check(exe, source)
            for args in (("run", "-t", "interp"), ("build", "-t", "native", "-o", "out"), ("test", "-t", "interp")):
                out = run(exe, source, *args, status=1)
                assert reason in out.stdout + out.stderr, (exe, suffix, args, out.stdout, out.stderr)
    source.with_name("errors.qq").write_text("type Read=retry|timeout\ntype Slow=timeout\n", encoding="utf-8")
    source.write_text("""import errors as p
struct Reader: call OwnedFn(uint) uint!p.Read-p.Slow
_unused<T>(f OwnedFn() uint!p.Read-p.Slow, x T) uses alloc: _=f
make() (OwnedFn() uint) uses alloc: move || { 1 }
read(n uint) uint!bad(uint): fail bad(n)
main() uint uses alloc:
 use f=make()
 r=Reader{move |n| { if n==0: fail retry; n+1 }}
 miss=r.call(0) !retry: 9
 hit=r.call(20) !retry: 0
 value=read(12) catch bad(v): v
 f()+miss+hit+value-43
""", encoding="utf-8")
    for exe in compilers:
        for target in ("interp", "native"):
            run(exe, source, "run", "-t", target)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    compilers = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-callable-contracts-") as tmp:
        source = Path(tmp) / "main.qq"
        source.write_text(SIGNATURES, encoding="utf-8")
        for exe in compilers:
            signatures(exe, source)
        for style in ("--canon", "--pretty", "--dense"):
            source.write_text(SIGNATURES, encoding="utf-8")
            formatted = run(compilers[1], source, "fmt", style).stdout
            source.write_text(formatted, encoding="utf-8")
            assert run(compilers[1], source, "fmt", style).stdout == formatted, style
            for exe in compilers:
                signatures(exe, source)
        for program in PARSER_CONTROLS:
            source.write_text(program, encoding="utf-8")
            for exe in compilers:
                run(exe, source, "run", "-t", "interp")
        alias_layout(compilers, source)
        type_limits(compilers, source)
        rejections(compilers, source)
        nominal_mismatches(compilers, source)
        rejected_operand_diagnostics(compilers, source)
        run_closed(compilers, source)
        gates(compilers, source)
        committed_sites(compilers)
        doc_gates(compilers[1], source)
    print("Callable signatures, format round trips, diagnostics and codegen gates agree")


if __name__ == "__main__":
    main()
