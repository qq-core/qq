#!/usr/bin/env python3
"""Check callback inference and recovery in both compilers."""
import argparse
from itertools import permutations
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
ARMS = ("  0: factory()()\n", "  1: return probe(2)\n", "  _: 11\n")
PROGRAM = """probe(k uint):
 match k:
{arms}
factory(): leaf

leaf(): probe(2)

main() uint:
{checks}
 0
"""
LITERAL_CHECK = " if probe(2) != 11: return 1"
RUNTIME_ARMS = ARMS[0] + "  1: return probe(3)\n  _: none ?? (10 + k)\n"
RUNTIME_CHECKS = """ if probe(0) != 12: return 1
 if probe(1) != 13: return 2
 if probe(2) != 12: return 3
 if probe(9) != 19: return 4"""
VOID = """leaf() {}
factory(): leaf

main() uint:
 if factory()() != 11: return 1
 0
"""
NOT_CALLABLE = """leaf() {}
factory(): leaf()
main(): factory()()
"""

GENERIC_TAIL = """struct Item: n uint

read<T>(v T) uint: v.n

read_later(): read(factory()())

main() uint:
 if read_later() != 41: return 1
 0

factory(): leaf

leaf(): Item{41}
"""


# Keep the captured return and the inferred error together. Retrying the call
# after the error payload settles must preserve the closure's return type.
OPTIONAL_RESULT = """take<T>(f fn() ?T) ?T: f()
scoped<T>(f Fn() ?T) ?T: f()
owned<T>(f OwnedFn() ?T) ?T uses alloc: f()
apply<T>(f OwnedFn(uint) ?T) ?T uses alloc: f(7)
mixed<T>(a OwnedFn() ?T, b Fn() ?T) uint uses alloc: T.size
leaf<K>(k K = true) ?K: fail bad(k)
drive<T,U>(f fn() ?U!bad(T)) uint: 0
pair<T>(a fn() ?T, b fn() ?T) uint: T.size
signed<T>(f fn() ?T, x T = -200) uint: T.size
floating<T>(f Fn() ?T, x T = 5.0) uint: T.size
context<T>(f fn() ?T) uint: 2 as T
identity<T>(v T) T: v
small() byte: 1
large() uint: 512
tiny() i8: 1
single() f32: 3.0
main() uint uses alloc:
 flag = take(|| true)
 if !(flag ?? false): return 1
 msg = "hello"
 text = scoped(|| { return msg })
 if (text ?? "") != msg: return 2
 if pair(|| small(), || large()) != uint.size: return 3
 if pair(b=|| large(), a=|| small()) != uint.size: return 4
 if signed(|| tiny()) != int.size: return 5
 if floating(|| single()) != f64.size: return 6
 if context(|| -0) != 2: return 7
 if pair(|| single(), || 3.5) != f64.size: return 8
 if pair(|| 3.5, || single()) != f64.size: return 9
 if (take(|| -1) ?? 0) >= 0: return 10
 if (scoped(|| { return -9223372036854775808 }) ?? 0) >= 0: return 11
 if pair(|| 2 as i8, || { return 3 as i8 }) != i8.size: return 12
 if pair(|| 2 as i8, || -200) != int.size: return 13
 if pair(|| -200, || 2 as i8) != int.size: return 14
 if context(|| identity(-0)) != 2: return 15
 enabled = true
 captured = owned(move || { return enabled })
 if !(captured ?? false): return 16
 word = owned(move || { "hello" })
 if (word ?? "") != msg: return 17
 typed = apply(move |x uint| { x == 7 })
 if !(typed ?? false): return 18
 inferred = apply(move |x| { x == 7 })
 if !(inferred ?? false): return 19
 if mixed(move || { -200 }, || 2 as i8) != int.size: return 20
 if mixed(b=|| 2 as i8, a=move || { -200 }) != int.size: return 21
 drive(|| leaf()?)
"""


OPTIONAL_TAIL = """import std/collections
import std/par

struct Item: n uint

item() ?Item: Item{7}
invoke<R>(f Fn() R) R: f()
invoke_pointer<R>(f fn(bool) R, b bool) R: f(b)

scoped(b bool): invoke(|| { if b { none } else { item() } })
pointed(b bool): invoke_pointer(|missing| { match missing {true: none, _: item()} }, b)

shared(populated bool) uint uses alloc sync:
 use lock = par.shared_lock(collections.deque_new<Item>())
 if populated:
  lock.mutate(|q| { q.push_back(Item{7}) })
 result = lock.with_mut(|q| {
  if q.is_empty() { none } else { q.pop_front() }
 })
 (result ?? Item{0}).n

main() uint uses alloc sync:
 if scoped(true) != none || (scoped(false) ?? Item{0}).n != 7: return 1
 if pointed(true) != none || (pointed(false) ?? Item{0}).n != 7: return 2
 if shared(false) != 0 || shared(true) != 7: return 3
 0
"""


def invoke(exe, source, *args, sdk=ROOT / "std"):
    return subprocess.run(
        [exe, *args, source.name],
        cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1"),
        capture_output=True,
        text=True,
        timeout=30,
    )


def require(condition, context):
    if not condition:
        raise AssertionError(context)


def check(exe, source, errors=(), mode=()):
    result = invoke(exe, source, "check", "--json", *mode)
    require(result.stdout, (exe, source, result))
    report = json.loads(result.stdout)
    require(result.returncode == bool(errors) and report["ok"] == (not errors), result)
    require(tuple((row["line"], row["code"]) for row in report.get("errors", ())) == errors, report)
    return report


WITH_MUT = """import std/par
struct State: n uint
main() uses alloc sync:
 use state = par.shared_lock(State{0})
 state.with_mut(|p| { p.n += 1 })
"""
MIXED_RESULTS = """empty() {}
mixed<R>(f Fn() R) uint:
 value=f()
 unrelated=empty()
 0
run<R>(f Fn() R) uint: mixed(f)
"""


def value_errors(compilers, source, mode, sdk):
    a, b = [invoke(exe, source, "check", *mode, "--json", sdk=sdk) for exe in compilers]
    require((a.returncode, a.stdout, a.stderr) == (b.returncode, b.stdout, b.stderr), (a, b))
    require(a.returncode == 1 and not a.stderr, a)
    return json.loads(a.stdout)["errors"]


def generic_value_attribution(compilers, source):
    message = "expression must produce a value"
    origin = {"file": source.name, "line": 5, "col": 2, "reason": "generic function instantiated here", "chain": []}
    source.write_text(WITH_MUT, encoding="utf-8")
    for mode in ((), ("--safety-cfg-cutover",)):
        row, = value_errors(compilers, source, mode, ROOT / "std")
        require((row["file"], row["code"], row["msg"], row["origin"]) == ("std/par.qq", "E116", message, origin), row)
        line = (ROOT / row["file"]).read_text(encoding="utf-8").splitlines()[row["line"] - 1]
        require("".join(line[row["col"] - 1:].split()).startswith("f(&p.val)"), row)
        for exe in compilers:
            plain = invoke(exe, source, "check", *mode)
            require(
                plain.returncode == 1 and f":{row['line']}:{row['col']}: error[E116]: {message}" in plain.stderr,
                plain,
            )
            require(f"{source.name}:5:2: note: {origin['reason']}" in plain.stderr, plain)
            compact = invoke(exe, source, "check", *mode, "--compact")
            require(compact.returncode == 1 and not compact.stderr, compact)
            require(f"{row['file']}:{row['line']}:{row['col']} E116 {message}" in compact.stdout, compact)
            require(f"(origin at {source.name}:5:2" in compact.stdout, compact)
    for repaired in (WITH_MUT.replace(".with_mut(", ".mutate("), WITH_MUT.replace("p.n += 1 }", "p.n += 1; p.n }")):
        source.write_text(repaired, encoding="utf-8")
        for mode in ((), ("--safety-cfg-cutover",)):
            for exe in compilers:
                result = invoke(exe, source, "check", *mode, "--json")
                require(result.returncode == 0 and json.loads(result.stdout)["ok"] is True, result)

    sdk = source.parent / "sdk"
    sdk.mkdir()
    (sdk / "value_probe.qq").write_text(MIXED_RESULTS, encoding="utf-8")
    # Returning a value fixes the callback-dependent error only.
    for callback, sites in (("{}", [(3, 8), (4, 12)]), ("uint: 1", [(4, 12)])):
        source.write_text(
            f"import std/value_probe\ncallback() {callback}\nmain() uint: value_probe.run(callback)\n", encoding="utf-8"
        )
        call = dict(origin, line=3, col=14)
        for mode in ((), ("--safety-cfg-cutover",)):
            rows = value_errors(compilers, source, mode, sdk)
            require([(row["line"], row["col"]) for row in rows] == sites, rows)
            expected = ("std/value_probe.qq", "E116", message, call)
            require(all((row["file"], row["code"], row["msg"], row["origin"]) == expected for row in rows), rows)


UNTYPED_ARGUMENT = """_apply<F>(f F) uint: f(1)
wrap() { _apply(|x| x + 1) }
main() uint: wrap()
"""


def untyped_generic_argument(compilers, source):
    template, wrapper, entry = UNTYPED_ARGUMENT.splitlines()
    (source.parent / "helper.qq").write_text(template + "\n", encoding="utf-8")
    (source.parent / "peer.qq").write_text("struct Result: value uint\n", encoding="utf-8")
    (source.parent / "api.qq").write_text(
        "import peer\napply<F>(cb F) peer.Result: peer.Result{value=cb(1)}\n", encoding="utf-8"
    )
    cases = (
        (UNTYPED_ARGUMENT, ((2, "E116"),)),
        ("import api\nwrap() {api.apply(cb=|x|x+1)}\nmain() uint: wrap().value\n", ((2, "E116"),)),
        (UNTYPED_ARGUMENT.replace("uint: f(1)", "F: f"), ((2, "E116"),)),
        (f"{template}\n{wrapper}\nmain() uint: wrap() + _apply(5)\n", ((2, "E116"), (1, "E110"))),
        (f"import helper\n{wrapper.replace('_apply', 'helper._apply')}\n{entry}\n", ((2, "E113"), (2, "E116"))),
    )
    for text, errors in cases:
        source.write_text(text, encoding="utf-8")
        for mode in ((), ("--safety-cfg-cutover",)):
            for exe in compilers:
                report = check(exe, source, errors, mode)
                missing, = [row for row in report["errors"] if row["code"] == "E116"]
                require("cannot infer type for lambda parameter 'x'" in missing["msg"], report)
    fixed = UNTYPED_ARGUMENT.replace("|x|", "|x uint|").replace("main() uint: wrap()", "main() uint: wrap() - 2")
    source.write_text(fixed, encoding="utf-8")
    for exe in compilers:
        result = invoke(exe, source, "run", "-t", "interp")
        require((result.returncode, result.stdout, result.stderr) == (0, "", ""), result)


def callback_hints(source):
    (source.parent / "values.qq").write_text("""struct Item: v int
apply<T,U>(x T, f Fn(Item,T) U) U: f(Item{10},x)
""", encoding="utf-8")
    source.write_text("""import values
struct Item: v str
struct Box<T>: val T
struct Pair<A,B>:
 first A
 second ?B
partial<T,R>(x T, f fn(Pair<T,R>) R) R: f(Pair<T,R>{x,none})
Box<X>.apply<T,R>(x T, f fn(X,T) R) R: f(val,x)
forward<X>(b Box<bool>, x X) uint: b.apply(x, |flag bool,v X| v).len
boxed<T,U>(x T, f Fn(Box<T>) U) U: f(Box<T>{x})
pair<T,U>(x T, f Fn(T[2]) U) U: f([x,x])
owned<T,U>(x T, f OwnedFn(Box<T>) U) U: f(Box<T>{x})
chain<T,R>(make fn() T, map fn(Box<T>) R) R: map(Box<T>{make()})
outer<T>(s T) int: boxed(21 as int, |b| b.val * 2)
main() int uses alloc:
 assert(outer("text")==42)
 assert(partial("abc", |p| p.first).len==3)
 assert(forward(Box<bool>{true},"abc")==3)
 assert(pair(21 as int, |a| a[0]+a[1])==42)
 assert(owned(21 as int, move |b| { b.val * 2 })==42)
 assert(values.apply(32 as int, |it,x| it.v+x)==42)
 assert(chain(map=|b Box<str>| b.val,make=|| "abc").len==3)
 0
""", encoding="utf-8")


def check_and_run(compilers, source):
    for exe in compilers:
        for mode in ((), ("--safety-cfg-cutover",)):
            check(exe, source, mode=mode)
        for target in ("interp", "native"):
            result = invoke(exe, source, "run", "-t", target)
            require((result.returncode, result.stdout, result.stderr) == (0, "", ""), result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-callback-return-") as tmp:
        source = Path(tmp) / "main.qq"
        for exe in (args.qqc.resolve(), args.qq.resolve()):
            for order in permutations(ARMS):
                source.write_text(PROGRAM.format(arms="".join(order), checks=LITERAL_CHECK), encoding="utf-8")
                check(exe, source)
            runtime = PROGRAM.format(arms=RUNTIME_ARMS, checks=RUNTIME_CHECKS)
            source.write_text(runtime, encoding="utf-8")
            for target in ("interp", "native"):
                result = invoke(exe, source, "run", "-t", target)
                require(result.returncode == 0, (exe, target, result))
            source.write_text(VOID, encoding="utf-8")
            check(exe, source, ((5, "E116"),))
            source.write_text(NOT_CALLABLE, encoding="utf-8")
            report = check(exe, source, ((3, "E110"),))
            require("cannot call value of type 'void'" in report["errors"][0]["msg"], report)
        compilers = args.qqc.resolve(), args.qq.resolve()
        for program in (OPTIONAL_TAIL, OPTIONAL_RESULT):
            source.write_text(program, encoding="utf-8")
            check_and_run(compilers, source)
        callback_hints(source)
        check_and_run(compilers, source)
        for call in ('|| "ok", |b| b.val', 'map=|b| b.val, make=|| "ok"'):
            source.write_text(f"""struct Box<T>: val T
chain<T,R>(make fn() T, map fn(Box<T>) R) R: map(Box<T>{{make()}})
probe() uint: chain({call}).len
""", encoding="utf-8")
            for exe in compilers:
                for mode in ((), ("--safety-cfg-cutover",)):
                    check(exe, source, ((3, "E109"), (3, "E116")), mode)
        generic_value_attribution(compilers, source)
        untyped_generic_argument(compilers, source)
        # Stage 0 separately instantiates read<uint> before the callback settles.
        source.write_text(GENERIC_TAIL, encoding="utf-8")
        check(args.qq.resolve(), source)
        result = invoke(args.qq.resolve(), source, "run", "-t", "interp")
        require(result.returncode == 0, result)
    print("PASS recursive callback return inference in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
