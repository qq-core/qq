#!/usr/bin/env python3
"""Check callable error contracts, adapters and execution in both compilers."""

import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

from callable_execution import borrowed, diagnostics, pointers, run, typed
from test_stdlib_inline import check as check_fixture

ROOT = Path(__file__).resolve().parents[1]
INVALID = "fallible callback requires a resolved, nonempty set of error tags"
CALLABLE_GATE = "callback error sets must resolve to one or more tags"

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
    ("cannot construct", INVALID, "make() (OwnedFn() uint!{}) uses alloc: move || { 1 }"),
    ("cannot construct in a surviving arm", INVALID, """make(stop bool) (OwnedFn() uint!{})!stop uses alloc:
 if stop: fail stop
 else: move || { 1 }"""),
    ("cannot invoke", INVALID, "invoke(f OwnedFn() uint!{}) uint uses alloc: f()"),
    ("open versus empty", "OwnedFn", "use_it(f OwnedFn() uint!{}) uses alloc: _=f\nfwd(f OwnedFn() uint!) uses alloc: use_it(f)"),
    ("different payload types", "OwnedFn",
     "use_it(f OwnedFn() uint!bad(byte)) uses alloc: _=f\nfwd(f OwnedFn() uint!bad(uint)) uses alloc: use_it(f)"),
)

PARSER_CONTROLS = (
    "f(cb Fn() uint!bad): _=cb\nmain(): return\n",
    "_unused<T>(f Fn() uint!bad, x T): _=f\nmain(): return\n",
    "struct Wrap<T>: cb Fn() uint!bad, x T\nmain(): return\n",
    # The second > of a split token is still between the inner callable and !.
    "struct Box<T>: value T\nf() Box<OwnedFn() Box<uint>>!bad: fail bad\nmain(): return\n",
    # The first parse of <OwnedFn()!bad(uint) is abandoned as a generic application.
    "unused<T>(x T) bool:\n lo=0\n lo<OwnedFn()!bad(uint): 0\nmain(): return\n",
)


def check(exe, source):
    row = json.loads(run(exe, source, "check", "--json").stdout)
    if row["ok"] is not True:
        raise AssertionError((exe, row))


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
        if fns[name]["params"][0]["ty"] != label:
            raise AssertionError((exe, name, fns[name]))
    if fns["factory"]["ret"] != callback or fns["factory"]["err_payloads"] != {"outer": "byte"}:
        raise AssertionError(fns)
    if fns["legacy"]["ret"] != "OwnedFn() uint" or fns["legacy"]["err_payloads"] != {"outer": "byte"}:
        raise AssertionError(fns)
    if fns["braced"]["ret"] != "OwnedFn() uint" or fns["braced"]["errs"] != ["outer"]:
        raise AssertionError(fns)
    plain = run(exe, source, "sigs", "--no-deps").stdout
    factory = next(line for line in plain.splitlines() if line.startswith("factory("))
    if f") ({callback})!outer(byte)" not in factory:
        raise AssertionError((exe, factory))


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
        if aliases != {"Outer": {"nested": nested}, "Inner": {"overflow": "byte[24]"}}:
            raise AssertionError((exe, aliases))
        if (records["Holder"]["size"], records["Sized"]["size"]) != (24, 24):
            raise AssertionError((exe, records))
        if records["Holder"]["fields"][0]["ty"] != f"OwnedFn() uint!nested({nested})":
            raise AssertionError((exe, records))
    # Declaration order must not change the expansion of a nested contract.
    kinds = ("OwnedFn", "Fn", "fn")
    for kind in kinds:
        inner = f"{kind}() uint!Inner"
        source.write_text(f"type Outer=nested({inner})\ntype Inner=wait|end\n", encoding="utf-8")
        for exe in compilers:
            check(exe, source)
            module, = json.loads(run(exe, source, "sigs", "--json", "--layout", "--no-deps").stdout)["modules"]
            outer = next(a for a in module["err_aliases"] if a["name"] == "Outer")
            if outer["err_payloads"] != {"nested": f"{kind}() uint!end|wait"}:
                raise AssertionError((exe, outer))

        # Include cycles that cross callable kinds in either direction.
        for other in kinds:
            source.write_text(f"type Outer=nested({inner})\ntype Inner=other({other}() uint!Outer)\n", encoding="utf-8")
            for exe in compilers:
                errors = [(code, line) for code, line, _, _ in diagnostics(exe, source)]
                if sorted(errors) != [("E117", 1), ("E117", 2)]:
                    raise AssertionError((exe, kind, other, errors))


def complexity_cases():
    callable_limit = "fallible OwnedFn type exceeds the type complexity limit"
    generic_limit = "monomorphization depth limit exceeded"
    # Each OwnedFn adds a wrapper and a signature, including inside a generic argument.
    nested = "OwnedFn() " * 31
    yield f"accept(f {nested}*uint) uses alloc: _=f\n", None
    yield f"accept(f {nested}OwnedFn() uint) uses alloc: _=f\n", "OwnedFn type exceeds the type complexity limit"
    for prefix, error in (("*", None), ("**", generic_limit)):
        yield f"struct Wrap<T>: item T\naccept(x Wrap<{prefix}{nested}uint>) uses alloc: _=x\n", error

    for count in (509, 510):
        tags = "|".join(f"tag{i}" for i in range(count))
        yield f"accept(f OwnedFn() uint!{tags}) uses alloc: _=f\n", None if count == 509 else callable_limit

    # Independent specializations share a count budget. Reusing an instance at capacity still works.
    groups = ["struct Unit<T>: item *T"]
    for i in range(128):
        groups.append(f"struct Group{i}:")
        groups.extend(f" f{j} Unit<byte[{i * 128 + j + 1}]>" for j in range(128))
    full = "\n".join([*groups, "struct Last:", " reuse Unit<byte[1]>", ""])
    yield full, None
    count_limit = "generic specialization limit of 16384 reached. Use fewer distinct type arguments"
    yield full + " next Unit<byte[16385]>\n", count_limit

    # A generic owner needs one instance for its type and one for automatic cleanup.
    owner = """struct Box<T>: value T
Box<T>.close(): _=value
main() uint { use b=Box<uint>{2};b.value }
"""
    yield "\n".join([*groups[:-2], owner]), None
    yield "\n".join([*groups[:-1], owner]), count_limit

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
            if errors != [("E020", message)]:
                raise AssertionError((exe, row))


def rejections(compilers, source):
    for name, reason, program in REJECTIONS:
        source.write_text(program + "\n", encoding="utf-8")
        results = []
        for exe in compilers:
            errors = diagnostics(exe, source)
            if len(errors) != 1 or errors[0][0] != "E116" or reason not in errors[0][3]:
                raise AssertionError((exe, name, errors))
            results.append(errors)
        if results[0] != results[1]:
            raise AssertionError((name, results))


def preconditions(compilers, source):
    checks = [(exe, "check", "--safety-cfg-cutover") for exe in compilers]
    checks.extend((compilers[1], cmd) for cmd in ("check", "verify", "safety"))
    guarded = "positive(x int) int req x>0: x\n"
    reader = "iface Read: read(x int) int\nstruct Meter: count int\n"
    use = "sample(m Read) int: m.read(3)\nmain():\n a=Meter{}\n _=sample(&a)\n"
    for program in (
        guarded + "main(): f=positive\n",
        guarded + "main(): f ?fn(int) int=positive\n",
        guarded + "take(f Fn(int) int!missing): _=f\nmain(): take(positive)\n",
        "positive<T>(x T) T req x>0: x\nmain(): f Fn(int) int=positive<int>\n",
        "positive(x int) int req x>0:\n f=positive\n x\nmain(): _=positive(3)\n",
        reader + "Meter.read(x int) int req x>0: x\n" + use,
    ):
        source.write_text(program, encoding="utf-8")
        expected = diagnostics(compilers[0], source)
        if len(expected) != 1 or expected[0][0] != "E116" or "precondition" not in expected[0][3]:
            raise AssertionError(expected)
        for exe, *cmd in checks:
            row = json.loads(run(exe, source, *cmd, "--json", status=1).stdout)
            errors = [(e["code"], e["line"], e["col"], e["msg"]) for e in row["errors"]]
            if errors != expected:
                raise AssertionError((exe, cmd, errors, expected))

    source.write_text(guarded + reader + "Meter.read(x int) int ens ret==x: x\n" + use
                      + " f=checked\n _=f(0)\nchecked(x int) int: if x>0: positive(x) else: 0\n", encoding="utf-8")
    for exe in compilers:
        check(exe, source)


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
        if errors != expected:
            raise AssertionError((exe, expected, errors))


def rejected_operand_diagnostics(compilers, source):
    invalid = ("E116", 3, 2, INVALID)
    for program, operand_error in (
        ('''later() uint: 1
reject(cb OwnedFn(str,uint) uint!, n uint) uint uses alloc mem:
 cb(f"{n}", later())
''', ("E116", 3, 5, "type mismatch: expected 'str', got 'Buf' (bind the buffer as b and pass b.as_str())")),
        ('''keep(cb OwnedFn(uint) uint!) (OwnedFn(uint) uint!) uses alloc: cb
reject(cb OwnedFn(uint) uint!) uint uses alloc:
 keep(cb)(true)
''', ("E116", 3, 11, "type mismatch: expected 'uint', got 'bool'")),
    ):
        source.write_text(program, encoding="utf-8")
        for exe in compilers:
            errors = diagnostics(exe, source)
            if errors != [invalid, operand_error]:
                raise AssertionError((exe, errors))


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
        if rows[0] != rows[1] or [e[0] for e in rows[0]] != [code]:
            raise AssertionError((program, rows))


def committed_sites(compilers):
    fixture = "selfhost/tests/callable_sites.qq"
    expected = Counter([(fixture, "callable contracts keep only committed source sites")])
    for exe in compilers:
        check_fixture(exe, "native", False, (fixture,), expected)


def doc_gates(qq, source):
    for suffix, issue in (
        ("!missing", None),
        ("!", CALLABLE_GATE),
        ("!missing(uint)", None),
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
        if case["ok"] != (issue is None) or row["total"] != 1:
            raise AssertionError((suffix, row))
        if issue:
            if case["name"] != "<doc>" or issue not in result.stderr:
                raise AssertionError((suffix, result))
        elif case["name"] != "callable declaration" or result.stderr:
            raise AssertionError((suffix, result))


def gates(compilers, source):
    for suffix in (
        "!", "!{}", "!Read-retry-timeout", "!unknown.Read|other", "!Read-unknown.Slow",
        "!timeout(T)-timeout", "!timeout(T)|unknown.Read",
    ):
        source.write_text(f"""type Read=retry|timeout
_unused<T>(f OwnedFn() uint{suffix}, x T) uses alloc: _=f
main(): return
test "infallible body": assert(true)
""", encoding="utf-8")
        for exe in compilers:
            check(exe, source)
            for args in (("run", "-t", "interp"), ("build", "-t", "native", "-o", "out"), ("test", "-t", "interp")):
                out = run(exe, source, *args, status=1)
                if CALLABLE_GATE not in out.stdout + out.stderr:
                    raise AssertionError((exe, suffix, args, out.stdout, out.stderr))
    source.with_name("errors.qq").write_text("type Read=retry|timeout\ntype Slow=timeout\n", encoding="utf-8")
    source.write_text("""import errors as p
type Status=timeout(uint)
struct Reader: call OwnedFn(uint) uint!p.Read-p.Slow
_unused<T>(f OwnedFn() uint!p.Read-p.Slow, x T) uses alloc: _=f
_generic<T>(f OwnedFn() uint!timeout(T), g fn() uint!timeout(T), h Fn() uint!timeout(T)) uses alloc:
 _=f
 _=g
 _=h
recover(f OwnedFn(uint) uint!timeout(uint), x uint) uint uses alloc:
 f(x) catch timeout(n): n
make() (OwnedFn() uint) uses alloc: move || { 1 }
read(n uint) uint!bad(uint): fail bad(n)
main() uint uses alloc:
 use f=make()
 r=Reader{move |n| { if n==0: fail retry; n+1 }}
 miss=r.call(0) !retry: 9
 hit=r.call(20) !retry: 0
 value=read(12) catch bad(v): v
 expired OwnedFn(uint) uint!Status=move |n| { fail timeout(n) }
 f()+miss+hit+value+recover(expired,7)-50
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
        source = Path(tmp).resolve() / "main.qq"
        source.write_text(SIGNATURES, encoding="utf-8")
        for exe in compilers:
            signatures(exe, source)
        for style in ("--canon", "--pretty", "--dense"):
            source.write_text(SIGNATURES, encoding="utf-8")
            formatted = run(compilers[1], source, "fmt", style).stdout
            source.write_text(formatted, encoding="utf-8")
            if run(compilers[1], source, "fmt", style).stdout != formatted:
                raise AssertionError(style)
            for exe in compilers:
                signatures(exe, source)
        for program in PARSER_CONTROLS:
            source.write_text(program, encoding="utf-8")
            for exe in compilers:
                run(exe, source, "run", "-t", "interp")
        alias_layout(compilers, source)
        type_limits(compilers, source)
        rejections(compilers, source)
        preconditions(compilers, source)
        nominal_mismatches(compilers, source)
        rejected_operand_diagnostics(compilers, source)
        borrowed(compilers, source)
        pointers(compilers, source)
        typed(compilers, source)
        run_closed(compilers, source)
        gates(compilers, source)
        committed_sites(compilers)
        doc_gates(compilers[1], source)
    print("Callable signatures, format round trips, diagnostics and codegen gates agree")


if __name__ == "__main__":
    main()
