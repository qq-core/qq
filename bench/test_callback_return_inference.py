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
wide() ?u16: 478
mark(b bool): assert(b)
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
 if context(|| { x = 0; return identity(-0) }) != 2: return 22
 if context(|| { match true { true: -0, _: -0 } }) != 2: return 23
 if context(|| { x = 1 + 2; if x == 0 { return identity(-0) }; return -0 }) != 2: return 24
 if pair(|| { mark(true); return none }, || tiny()) != i8.size: return 25
 if mixed(move || { mark(enabled); none }, || 478 as u16) != u16.size: return 26
 if mixed(move || { small() }, || { mark(if enabled: return wide() else: true); return none }) != u16.size: return 27
 if mixed(move || { small() }, || { f=|| wide(); mark(enabled); none }) != byte.size: return 28
 if mixed(move || { small() }, || { for i..2 inv (if enabled {return wide()} else {true}) { mark(true) }; return none }) != u16.size: return 29
 drive(|| leaf()?)
"""


DEFERRED_CALLBACKS = """seed<T>(x T, f Fn(T) T) T: f(x)
size<T>(x T, f fn() T) uint: T.size
pair<T>(a fn() T, b fn() T) uint: T.size
mixed<T>(a OwnedFn(uint) T, b fn() T) uint uses alloc: T.size
maybe<T>(x ?T, f fn() ?T) ?T: f()
scoped<T>(f Fn() ?T) ?T: f()
owned<T>(f OwnedFn() ?T) ?T uses alloc: f()
options<T>(a fn() ?T, b fn() ?T) uint: T.size
chain<T>(a OwnedFn(uint) ?T, b Fn(T) ?T) uint uses alloc: T.size
fallback<T>(a OwnedFn(uint) ?T, b Fn(T) ?T, d T = 1.5) uint uses alloc: T.size
defaulted<T>(x ?T, f Fn(T) ?T, d T = 1.5) T: d
combine<T>(a ?T, b ?T, f Fn(T) T) uint: f(b ?? (0 as T)) as uint
produced<T>(a OwnedFn(uint) T, b OwnedFn(uint) T, f Fn(T) T) uint uses alloc: T.size
double<T>(x T) T: x + x
first<T>(a fn() T, b fn() T) uint: a() as uint
pick<T>(x T, y T = 256) T: y
keep<T>(x T, flag bool) T: x
tiny() i8: -2
small() byte: 1
identity<T>(x T) T: x
signed(x int) int: x - 1
main() uint uses alloc:
 x = tiny()
 if (scoped(|| x) ?? 0) != -2: return 1
 if (owned(move || { x + x }) ?? 0) != -4: return 2
 if (maybe(none, || { v = tiny(); return v }) ?? 0) != -2: return 3
 if (maybe(none, || "ok") ?? "") != "ok": return 4
 if (scoped(|| { if true { return signed(0) }; return 0 }) ?? 0) >= 0: return 5
 if seed(1, |v| tiny()) >= 0: return 6
 if seed(f=|v i8| v - 2, x=1) >= 0: return 7
 if size(127, || tiny()) != i8.size || size(128, || tiny()) != int.size: return 8
 if size(255, || small()) != byte.size || size(f=|| small(), x=256) != uint.size: return 9
 if pair(|| 1, || tiny()) != i8.size || pair(|| tiny(), || 1) != i8.size: return 10
 if pair(|| small(), || identity(256)) != uint.size: return 11
 if options(|| 256, || small()) != uint.size || options(|| small(), || 256) != uint.size: return 12
 if mixed(move |v uint| { 1 }, || tiny()) != i8.size: return 13
 if mixed(b=|| tiny(), a=move |v uint| { 1 }) != i8.size: return 14
 if (seed(none, |v| small()) ?? 0) != 1: return 15
 if (maybe(256, || small()) ?? 0) != 1: return 16
 if options(|| tiny(), || none) != i8.size || options(|| none, || tiny()) != i8.size: return 17
 if pair(|| tiny(), || 1 + 1) != i8.size || pair(|| 1 + 1, || tiny()) != i8.size: return 18
 if (maybe(tiny(), || -0) ?? 1) != 0: return 19
 if chain(move |i uint| { identity(-0) }, |v| tiny()) != i8.size: return 20
 if pair(|| identity(256), || 1 as u16) != u16.size: return 21
 if pair(|| identity(identity(256)), || 1 as u16) != uint.size: return 22
 if options(|| 1 as u16, || identity(identity(256))) != uint.size: return 23
 if pair(|| pick(1), || small()) != uint.size: return 24
 if first(|| double(128), || small()) != 256: return 25
 if first(b=|| small(), a=|| double(128)) != 256: return 26
 if pair(|| double(128), || tiny()) != int.size: return 27
 if first(|| double(128), || tiny()) != 256: return 28
 identity = signed
 if (scoped(|| identity(-0)) ?? 0) != -1: return 29
 if first(|| (128 + 128) / 2, || small()) != 128: return 30
 if first(b=|| small(), a=|| 1024 / 32) != 32: return 31
 if first(|| (255 + 1) % 255, || small()) != 1: return 32
 if options(|| (1 << 8) / 2, || small()) != uint.size: return 33
 if pair(|| 64 + 62 + 1, || tiny()) != i8.size: return 34
 if pair(|| 64 + 63 + 1, || tiny()) != int.size: return 35
 if options(|| identity(120) + identity(12), || small()) != uint.size: return 36
 if pair(b=|| small(), a=|| { return if (if true { return 1024 } else { true }) { 1 } else { 2 } }) != uint.size: return 37
 if pair(|| { return match (if true { return 1024 } else { true }) { true: 1, _: 2 } }, || small()) != uint.size: return 38
 if pair(|| keep(1, if true { return 1024 } else { true }), || small()) != uint.size: return 39
 if fallback(move |i uint| { 1 }, |v| 2) != f64.size: return 40
 if fallback(b=|v| 2, a=move |i uint| { 1 }) != f64.size: return 41
 if combine(a=1 + 1, b=128 as byte, f=|v| v + v) != 0: return 42
 if combine(b=128 as byte, a=1 + 1, f=|v| v + v) != 0: return 43
 if produced(a=move |i uint| { 1 }, b=move |i uint| { 2 as byte }, f=|v| v) != byte.size: return 44
 if produced(b=move |i uint| { 2 as byte }, a=move |i uint| { 1 }, f=|v| v) != byte.size: return 45
 value = defaulted(4, |v| 1)
 empty = defaulted(f=|v| 1, x=none)
 if value != 1.5 || empty != 1.5: return 46
 0
"""


OPTIONAL_INPUT = """struct Item { n byte }
enum Phase { idle ready }
width<T>(x ?T) uint: T.size
pair<T>(x ?T, y ?T) uint: T.size
peer<T>(x ?T, y T) uint: T.size
apply<T>(x ?T, f Fn(T) T) ?T:
 if v=x: return f(v)
 none
take<T>(x ?T, f fn() ?T) uint: T.size
tiny() i8: -2
main() uint:
 v byte = 1
 s ?str = "ok"
 if width(v) != byte.size || width(tiny()) != i8.size: return 1
 if width("ok") != str.size || width(s) != str.size: return 2
 if width(-1) != int.size || width(2.5) != f64.size: return 3
 if width(Phase.idle) != Phase.size || width(true) != bool.size: return 4
 if pair(v, 2 as u16) != u16.size || pair(y=2 as u16, x=v) != u16.size: return 5
 if pair(x=none, y=2.5) != f64.size || pair(2.5, none) != f64.size: return 6
 if peer(v, 2 as uint) != uint.size || peer(y=2 as uint, x=v) != uint.size: return 7
 if take(2.5, || 1 as f32) != f32.size || take(f=|| none, x=true) != bool.size: return 8
 if (apply(Item{7}, |p| Item{p.n+1}) ?? Item{0}).n != 8: return 9
 if (apply(f=|b| !b, x=true) ?? true): return 10
 0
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


def incompatible_peers(compilers, source):
    source.write_text("""maybe<T>(x ?T, f fn() ?T) ?T: f()
fallback<T>(a OwnedFn(uint) ?T, b Fn(T) ?T, d T = 1.5) uint uses alloc: T.size
tiny() i8: -2
main() uses alloc:
 _ = maybe(x=tiny(), f=|| "ok")
 _ = maybe(f=|| "ok", x=tiny())
 _ = maybe(x=1 as byte, f=|| "ok")
 _ = maybe(f=|| "ok", x=1 as byte)
 _ = fallback(a=move |i uint| { tiny() }, b=|v| "ok")
 _ = fallback(b=|v| "ok", a=move |i uint| { tiny() })
""", encoding="utf-8")
    errors = tuple((line, "E116") for line in (5, 6, 5, 6, 7, 8, 9, 10, 9, 10))
    for exe in compilers:
        for mode in ((), ("--safety-cfg-cutover",)):
            report = check(exe, source, errors, mode)
            for row in report["errors"]:
                expected = "?uint" if row["line"] < 9 else "?f64"
                require(expected in row["msg"], row)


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
        for program in (OPTIONAL_INPUT, OPTIONAL_TAIL, OPTIONAL_RESULT, DEFERRED_CALLBACKS):
            source.write_text(program, encoding="utf-8")
            check_and_run(compilers, source)
        source.write_text("""seed<T>(x T, f Fn(T) T) T: f(x)
tiny() i8: -2
main():
 _ = seed<byte>(256, |v| v)
 _ = seed(f=|v byte| v, x=256)
 _ = seed(9223372036854775808, |v| tiny())
 _ = optional(true, |v byte| v)
 _ = seed(1 as uint, |v| tiny())

optional<T>(x ?T, f Fn(T) T) uint: T.size
""", encoding="utf-8")
        for exe in compilers:
            check(exe, source, tuple((line, "E116") for line in range(4, 9)))
        incompatible_peers(compilers, source)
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
