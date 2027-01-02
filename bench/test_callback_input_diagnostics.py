#!/usr/bin/env python3
"""Check that a bad callback declaration explains only its own lambda inputs."""

import argparse
from pathlib import Path
import tempfile

from test_generic_parameter_names import ROOT, check


def unknown(line, col, name="Missing"):
    return "E102", line, col, f"unknown type '{name}'"


def untyped(line, col, name):
    return "E116", line, col, f"cannot infer type for lambda parameter '{name}' (add a type annotation)"


def arity(col, want, got):
    return "E116", 2, col, f"wrong number of closure parameters. Expected {want}, found {got}"


def cases():
    callback = """next(x uint) uint: x+1
apply(f Fn(uint) uint) uint: f(7)
main():
 step=next
"""
    mismatch = "argument 1 of 'apply' expects 'Fn(uint) uint', got "
    hint = " (pass the function directly or call the pointer inside a closure)"
    yield "stored_pointer", callback + " _=apply(step)\n", [
        ("E116", 5, 10, mismatch + "'fn(uint) uint'" + hint)
    ]
    yield "pointer_repairs", callback + " _=apply(next)\n _=apply(|x|step(x))\n", []
    yield "different_result", callback.replace("uint: x+1", "bool: x!=0") + " _=apply(step)\n", [
        ("E116", 5, 10, mismatch + "'fn(uint) bool'")
    ]

    # A local can have exactly the same interned type as both results.
    yield "branches", """take(cb fn(Missing) uint) uint: 0
probe<T>(t bool) uint: take(if t { f fn(T) uint=|z| 8; |x| 7 } else { |y| 3 })
call() uint: probe<Unknown>(true)
""", [unknown(1, 6), unknown(3, 14, "Unknown"), untyped(2, 50, "z")]

    yield "indirect", """take(cb fn(Missing) uint) uint: 0
probe(t bool,p fn(fn(uint,uint) uint) uint) uint: take(if t { _=p(|u,v| 1); |x| 7 } else { |y| 3 })
""", [unknown(1, 6)]

    yield "named", """accept<T>(a fn(Missing) uint,b fn(uint,T) uint) uint: 0
probe() uint: accept<Unknown>(b=|v,y| 7,a=|x| 7)
""", [unknown(1, 11), unknown(2, 15, "Unknown"), untyped(2, 36, "y")]

    yield "mixed", """accept<T>(cb Fn(Missing,T) uint) uint: 0
probe() uint: accept<Unknown>(|x,y| 7)
""", [unknown(1, 11), unknown(2, 15, "Unknown"), untyped(2, 34, "y")]

    yield "returned", """accept<T>(cb fn(T) fn(Missing) uint) uint: 0
probe() uint: accept<Unknown>(|x| |y| 7)
""", [unknown(1, 11), unknown(2, 15, "Unknown"), untyped(2, 32, "x")]

    # A returned literal belongs to the checked body, including clones and early exits.
    for name, result, body, extra in (
        ("nested", "fn(uint) fn(Missing) uint", "|y| |z| 7", []),
        ("moved_result", "OwnedFn(Missing) uint", "move |y| { 7 }", []),
        ("return_annotation", "fn(Missing) uint", "|y Unknown| 7", [unknown(2, 27, "Unknown")]),
        ("return_short", "fn(Missing,uint) uint", "|y| 7", [arity(26, 2, 1)]),
        ("return_extra", "fn(Missing) uint", "|y,z| 7", [arity(29, 1, 2)]),
        ("local_return", "fn(Missing) uint", "other=|a uint| {return |b| 7}; return |c| 3", [untyped(2, 50, "b")]),
    ):
        yield name, f"""take(cb fn(uint) {result}) uint: 0
probe() uint: take(|x| {{ {body} }})
""", [unknown(1, 6), *extra]

    yield "early", """take(cb OwnedFn(uint) fn(Missing) uint) uint uses alloc: 0
probe() uint uses alloc: take(move |x| { if x==1 { return |y| 7 }; |z| 4 })
""", [unknown(1, 6)]

    yield "branch_result", """take(cb Fn(uint) fn(Missing) uint) uint: 0
probe() uint: take(|x| { if x==1 { |y| 7 } else { |z| 4 } })
""", [unknown(1, 6)]

    yield "mixed_result", """take<T>(cb fn(uint) fn(Missing,T) uint) uint: 0
probe() uint: take<Unknown>(|x| { |y,z| 7 })
""", [unknown(1, 9), unknown(2, 15, "Unknown"), untyped(2, 38, "z")]

    yield "valid_result", """take(cb fn(uint) fn(uint) uint) uint: 0
probe() uint: take(|x| { if x==1 { return |y| y }; |z| 4 })
""", []

    yield "owned", """accept(cb OwnedFn(Missing,uint) uint!bad) uint uses alloc: 0
probe() uint uses alloc: accept(move |x,y,z| { 7 })
""", [unknown(1, 8), arity(43, 2, 3)]

    # Even when the contract is rejected, a known input can still type the body.
    yield "bad_result", """accept(cb OwnedFn(uint) Missing) uint uses alloc: 0
probe() uint uses alloc: accept(move |x| { no_name })
""", [unknown(1, 8), ("E108", 2, 44, "undefined identifier 'no_name'")]

    yield "sibling", """accept<T>(cb OwnedFn(T,uint) Missing) uint uses alloc: 0
probe() uint uses alloc: accept<Unknown>(move |x,y| { 7 })
""", [unknown(1, 11), unknown(2, 26, "Unknown"), untyped(2, 48, "x")]

    # An explicit parameter can register a lambda before the final pass.
    for kind, effect, literal, decl_col, body_col in (
        ("OwnedFn", " uses alloc", "move |x|", 25, 42),
        ("fn", "", "|x uint|", 20, 31),
    ):
        for result in (".Same", "7"):
            errors = [unknown(3, decl_col)]
            if result == "7":
                errors.append(("E116", 4, body_col, "type mismatch: expected 'B', got 'uint'"))
            yield f"enum_{kind}_{result}", f"""enum A: Same(uint)
enum B: Same
take(cb {kind}(uint) B!bad(Missing)) uint{effect}: 0
probe() uint{effect}: take({literal} {{ {result} }})
""", errors

    for kind in ("fn", "Fn"):
        yield "fallible_" + ("scoped" if kind == "Fn" else "ptr"), f"""take(cb {kind}(uint) uint!bad(Missing)) uint: 0
probe() uint: take(|x| {{ if x==0: fail bad(x) else: x }})
""", [unknown(1, 23)]

    for annotation in ("", " void"):
        errors = [("E116", 1, 6, "OwnedFn parameters must have a value type")]
        if annotation:
            errors.append(("E116", 2, 37, "owned closure parameters must have a value type"))
        yield "void_explicit" if annotation else "void", f"""take(cb OwnedFn(void) uint) uint uses alloc: 0
probe() uint uses alloc: take(move |x{annotation}| {{ 7 }})
""", errors

    yield "explicit", """accept(cb ?fn(Missing,uint) uint) uint: 0
probe() uint: accept(|x AlsoMissing,y| 7)
""", [unknown(1, 8), unknown(2, 23, "AlsoMissing")]

    # Both callbacks have the same interned signature after inference.
    yield "inferred", """pair<T,F>(a F,b fn(fn(T) uint) F,c fn(Missing) uint) uint: 0
probe() uint: pair(|x| 7,|g| g,|y| 7)
""", [unknown(1, 34), untyped(2, 21, "x"),
      ("E116", 2, 30, "type mismatch: expected 'fn(<err>) uint', got 'fn(uint) uint'")]

    # A concrete sibling still guides a returned literal if its declared contract is incomplete.
    yield "peer", """known(v bool) uint: 1
take(cb OwnedFn(uint) (fn(uint) uint!bad(Missing))) uint uses alloc: 0
probe() uint uses alloc: take(move |x| { if x==0 { known } else { |y| y } })
""", [unknown(2, 38), ("E116", 3, 71, "type mismatch: expected 'uint', got 'bool'")]

    yield "peer_hole", """known(v bool) uint: 1
take<T>(cb OwnedFn(uint) (fn(T) uint!bad(Missing))) uint uses alloc: 0
probe() uint uses alloc: take<Other>(move |x| { if x==0 { known } else { |y| 7 } })
""", [unknown(2, 38), unknown(3, 26, "Other")]

    yield "peer_body", """known(v bool) uint: 1
take(cb OwnedFn(uint) (fn(Missing) uint!bad(Missing))) uint uses alloc: 0
probe() uint uses alloc: take(move |x| { match x { 0: known; _: |y| missing } })
""", [unknown(2, 6), unknown(2, 41), ("E108", 3, 69, "undefined identifier 'missing'")]

    # Each signature is cached once even when first used in a silent pass.
    yield "ordinary", """accept<T>(v Missing) uint: 0
probe(): _=|k uint| accept<uint>(k)
""", [unknown(1, 11)]

    yield "iterator", """struct Steps<T>: left T
Steps<T>.next() ?Missing: none
first():
 s=Steps<uint>{2}
 for _ in s: break
 _=s.next()
""", [unknown(2, 1)]

    yield "contextual", """accept<T>(cb Fn(Missing,T) uint) uint: 0
wrap<T>(f fn(T) uint,t T) uint: 1
early(): _=wrap(|k| accept<uint>(|x,y| 7),3)
probe() uint: accept<uint>(|x,y| 7)
""", [unknown(1, 11)]

    yield "interface", """iface Run: apply(cb fn(uint) uint) uint
struct Box<T>: x T
Box<T>.apply(cb fn(Missing) uint) uint: 0
as_run(v Run) uint: 1
probe() uint:
 b=Box<uint>{0}
 _=as_run(&b)
 b.apply(|x| 7)
""", [unknown(3, 14),
      ("E116", 7, 11, "method 'Box<uint>.apply' parameter 1 has type 'fn(<err>) uint', 'Run' expects 'fn(uint) uint'")]

    for got, inputs in enumerate(("", "x")):
        yield f"short{got}", f"""take(cb OwnedFn(Missing,uint) uint) uint uses alloc: 0
probe() uint uses alloc: take(move |{inputs}| {{ 7 }})
""", [unknown(1, 6), arity(31, 2, got)]

    yield "annotated_extra", """take(cb OwnedFn(Missing) uint) uint uses alloc: 0
probe() uint uses alloc: take(move |x,y uint| { 7 })
""", [unknown(1, 6), arity(39, 1, 2)]

    yield "order", """take(cb fn(Missing) uint) uint: 0
probe() uint: take(|x,y uint,z Missing2| 7)
""", [unknown(1, 6), arity(23, 1, 3), unknown(2, 30, "Missing2")]

    yield "transparent", """take(cb fn(Missing) uint) uint: 0
probe(t bool) uint: take(if t { (|x| 7)? } else { none ?? |y| 3 })
""", [unknown(1, 6)]

    yield "catch_arm", """take(cb fn(Missing) uint) uint: 0
probe() uint: take((|x| 7) catch { bad: |y| 3 })
""", [unknown(1, 6), untyped(2, 42, "y")]

    yield "coalesce", """take(cb fn(Missing) uint) uint: 0
probe<T>(v ?fn(T) uint) uint: take(v ?? |x| 7)
call() uint: probe<Other>(none)
""", [unknown(1, 6), unknown(3, 14, "Other"), untyped(2, 42, "x")]

    # The inferred callback uses drive's uint, even in a caller with its own T.
    yield "callee_scope", """import std/map
struct Bad: n uint
struct Box<T>: item T
guard<T>(x T, m ?*map.Map<T,uint> = none) uint: 7
drive<T>(x T, cb fn(Box<T>) uint) uint: 0
probe<T>(x T) uint: drive(1, |v| guard(v.item))
run() uint: probe(Bad{1})
""", []

    yield "shadow", """import std/map
struct T: n uint
struct Box<X>: item X
guard<K>(x K, m ?*map.Map<K,uint> = none) uint: 7
drive<T>(make fn() T, cb fn(Box<T>) uint) uint: 0
probe() uint: drive(|| 7, |v| guard(v.item))
""", []

    # This array fits for str. Only a final choice of uint should diagnose its size.
    guard = "leaf<K>(m ?*byte[K.size-uint.size-1] = none) ?K: none\n"
    yield "peer_default", guard + """ready() ?str: none
drive<T>(first fn() ?T, second fn() ?T) uint: 0
probe() uint: drive(|| ready(), || leaf())
""", []
    ordinary = guard + """drive<T>(first ?str, second fn() T) uint: 0
probe() uint: drive(leaf(), || 7)
"""
    yield "nested_default", ordinary, []
    yield "selected_default", ordinary + "follow() ?uint: leaf()\n", [
        ("E117", 1, 9, "array type exceeds maximum size of 1 GiB")]

    yield "caught_default", guard.replace(": none", ': fail bad("text")') + """ready() ?str: none
drive<T>(a fn() ?T, b fn() ?T) uint: 0
probe() uint: drive(|| ready(), || leaf() catch { bad(x): none })
""", []

    # The propagated payload comes from the body even when the result type defaults.
    yield "inferred_payload", """leaf<K>() ?K: fail bad("text")
drive<T,U>(f fn() ?U!bad(T)) uint: 0
probe() uint: drive(|| leaf()?)
""", []

    yield "open_default", """leaf<K>(k K = true) ?K!: fail bad(k)
drive<T,U>(f fn() ?U!bad(T)) uint: 0
probe() uint: drive(|| leaf()?)
""", []

    yield "valid", """accept<T>(cb Fn(T) uint) uint: cb(7)
probe(t bool) uint: accept<uint>(if t { |x| x } else { |y| 7 })
""", []


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    failures = []
    with tempfile.TemporaryDirectory(prefix="qq-callback-inputs-") as work:
        for name, text, expected in cases():
            source = Path(work) / (name + ".qq")
            source.write_text(text, encoding="utf-8")
            for exe in args.qqc.resolve(), args.qq.resolve():
                for flags in (), ("--safety-cfg-cutover",):
                    if issue := check(exe, source, expected, flags):
                        failures.append(f"{name} {exe.name} {flags} {issue}")
    if failures:
        raise SystemExit("\n".join(failures))
    print("PASS callback input diagnostics in both checker modes")


if __name__ == "__main__":
    main()
