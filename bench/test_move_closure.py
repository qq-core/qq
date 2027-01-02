#!/usr/bin/env python3
"""Check owned closure diagnostics, signatures and contextual move operators."""
from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CAPTURE_COPY = (
    "owned closure cannot capture 'self' or a value already captured by an enclosing closure. "
    "If the value is in scope and can be copied, bind a local copy in the scope that creates the move closure"
)
CASES = (
    ("receiver_capture", "E116", CAPTURE_COPY, """struct Count: n uint
Count.get() uint uses alloc:
 cb=move || { self.n }
 cb()
"""),
    ("unbound_receiver_capture", "E116", CAPTURE_COPY, """check() uint uses alloc:
 cb=move || { self.n }
 cb()
"""),
    ("parameter_named_self", "E116", CAPTURE_COPY, """check(self uint) uint uses alloc:
 cb=move || { self }
 cb()
"""),
    ("enclosing_capture", "E116", CAPTURE_COPY, """check() uint uses alloc:
 limit=7
 outer Fn() uint uses alloc=|| {
  cb=move |n uint| {
   if n>limit: fail over
   limit-n
  }
  cb(3) !over: 0
 }
 outer()
"""),
    ("malformed_capture_alternative", "E116", CAPTURE_COPY, """enum Choice:
 empty
 item(value uint)
struct Count: n uint
Count.get(later uint) uint uses alloc:
 outer Fn() uint uses alloc=|| {
  cb=move |c Choice| {
   match c {
    .empty | .item(self): self.n
    _: later
   }
  }
  _=cb
  0
 }
 outer()
"""),
    ("annotated_call_expression", "E010", "move |x uint| { x+1 }", """apply<F>(f F) uint: f(4)
main() uint uses alloc: apply(move |x: uint| x+1)
"""),
    ("typed_call_hint", "E108", "Add a block after the closing '|'", """sum(a,b uint) uint: a+b
main() uint:
 x=2
 uint=4
 sum(move |x uint| x+1)
"""),
    ("fallible_literal", "E116", "fallible move", """main() uint uses alloc:
 f OwnedFn()=move || { fail bad }
 0
"""),
    ("fallible_branch", "E116", "fallible move", """main() uint uses alloc:
 z=move || { fail bad }
 f OwnedFn()=if true: z else: return 1
 0
"""),
    ("result_guard", "E116", "signature does not match", """opt<F>(f F) ?F: f
main() uint uses alloc:
 f OwnedFn()=opt(move || { 8 }) else return 1
 0
"""),
    ("scoped_callback", "E116", "expected 'Fn(*uint)', got 'owned closure'", """test "scoped and owned callbacks":
 f Fn(*uint)=move |x *uint| { *x+=1 }
"""),
    ("scoped_extra_argument", "E116", "Expected 1, found 2", """take(f Fn(uint) uint) uint: f(2)
main() uint: take(|x, extra| x)
"""),
    ("scoped_extra_initializer", "E116", "Expected 1, found 2", """main() uint:
 f Fn(uint) uint=|x, extra| x
 f(2)
"""),
    ("pointer_extra_parameter", "E116", "Expected 0, found 1", """take(f fn() uint) uint: f()
main() uint: take(|extra| 3)
"""),
    ("owned_extra_argument", "E116", "Expected 1, found 2", """take(f OwnedFn(uint) uint) uint uses alloc: f(2)
main() uint uses alloc: take(move |x, extra| { x })
"""),
    ("owned_extra_initializer", "E116", "Expected 1, found 3", """main() uint uses alloc:
 f OwnedFn(uint) uint=move |x, extra, spare| { x }
 f(2)
"""),
    ("untyped_without_context", "E116", "add a type annotation", """main() uint:
 f=|x| x
 f(2)
"""),
    ("annotated_extra_parameter", "E116", "got 'Fn(uint, uint) uint'", """take(f Fn(uint) uint) uint: f(2)
main() uint: take(|x, extra uint| x)
"""),
    ("void", "E116", "must have a value type", 'test "void": f=move |p void| { 1 }\n'),
    ("return_capture", "E122", "returned value refers to local", """bad() *uint:
 n=0
 f=move || { &n }
 f()
"""),
    ("return_argument", "E122", "returned value refers to local", """bad() *uint:
 n=0
 f=move |p *uint| { p }
 f(&n)
"""),
    ("moved_argument", "E123", "moved owning value 'b'", """import std/str
bad() uses alloc:
 b=str.buf_from("hello")
 f=move |s str.Buf| { s }
 _=f(b)
 _=b.len
"""),
    ("borrowed_box_capture", "E122", "owned closure cannot capture borrowed or arena-backed value", """import std/box
main() uses alloc panic:
 b=box.new("view")
 f=move || { b.get().len }
 _=f()
"""),
    ("malformed", "E010", "expected a type", 'test "missing type": f=move |p *| { p }\n'),
    ("missing_pointee", "E010", "expected a type", 'test "missing type": f=move |p const ***, q uint| { p }\n'),
    ("missing_element", "E010", "expected a type", 'test "missing type": f=move |p ?[]| { p }\n'),
    ("depth", "E020", "nesting depth", 'test "depth": f=move |p ' + "*" * 520 + 'uint| { 1 }\n'),
    ("spelling", "E108", "try 'mode'", 'test "spelling":\n mode=false\n _=move || true\n'),
    ("expression", "E010", "move |x uint| { x+1 }", '''test "typed expression":
 f=move |x uint| x+1
 assert(f(4)==5)
'''),
    ("logical", "E108", "move || { x+1 }", '''test "zero arguments":
 x=41
 f=move || x+1
 assert(f()==42)
'''),
    ("duplicate_scoped_parameter", "E118", "duplicate parameter 'n'", """take(f Fn(uint,uint) uint) uint: f(2,3)
main() uint:
 bias=4
 take(|n,n| n+bias)
"""),
    ("duplicate_function_pointer_parameter", "E118", "duplicate parameter 'n'", """main() uint:
 f fn(uint,uint) uint=|n,n| n
 f(2,3)
"""),
    ("duplicate_wide_lambda_parameter", "E118", "duplicate parameter 'x0'",
     'test "wide lambda": f=|' + ','.join(f'x{i}' for i in range(16)) + ',x0 uint| x0\n'),
    ("malformed_duplicate_parameter", "E011", "expected type name", 'test "malformed closure": f=|n,n:| n\n'),
)
VALID = '''import std/box
import std/str

struct Flag: move bool
Flag.read(rhs bool) bool: move || rhs
read(use p Flag,rhs bool) bool: move || rhs
logic(move, rhs bool) bool: move || rhs
mask(move, a, b, c uint) uint: move | a + b | c
product(move, a, b, c uint) uint: move | a * b | c
sum(x,y uint) uint: x+y

test "spaces in an empty move closure header":
 braced=move | | { 3 }
 indented=move | |:
  7
 assert(braced()==3 && indented()==7)

test "logical and bitwise operators on a binding named move":
 assert(logic(false,true) && Flag{false}.read(true) && read(Flag{false},true))
 assert(mask(1,3,3,8)==15 && product(1,2,3,8)==15)
 move=1
 x=2
 y=4
 z=8
 assert(sum(move | x y | z)==15)
 assert(3 in (1+move || { 3 }()))

test "plain lambda parameters have separate scopes":
 f fn(uint,uint) uint=|_,_| 7
 g=|n uint| { h=|n uint| n+1; h(n) }
 assert(f(2,3)==7 && g(4)==5)

struct Count: n uint
Count.get() uint uses alloc:
 saved=self.n
 cb=move || { saved }
 cb()

_copy_self(self uint) uint uses alloc:
 saved=self
 cb=move || { saved }
 cb()

test "copy data before capturing from a receiver or an enclosing closure":
 assert(Count{3}.get()==3 && _copy_self(9)==9)
 limit=7
 outer Fn() uint uses alloc=|| {
  saved=limit
  cb=move |n uint| {
   if n>saved: fail over
   saved-n
  }
  ok=cb(3) !over: 0
  failed=cb(8) !over: 6
  ok+failed
 }
 assert(outer()==10)

test "braces keep closure syntax available":
 move=false
 assert(move || true)
 f=move || { 42 }
 g=move |x,y uint| { x+y }
 assert(f()==42 && g(1,2)==3)

apply<F>(f F) uint: f(4)

test "typed closure body and bitwise call arguments":
 assert(apply(move |x: uint| { x+1 })==5)
 assert(apply(move |x: uint|: x+1)==5)
 move=1
 x=2
 uint=4
 y=4
 assert(sum(move |x uint| x+1)==10)
 assert(sum(move |x, y: y| x+1)==10)

test "typed pointer closure parameter":
 n=4
 f=move |p *uint| { *p+=1 }
 f(&n)
 assert(n==5)

struct CapturedNode: id uint, next ?box.Box<CapturedNode>

test "move closures capture Boxes with owned payloads":
 scalar=box.new(42)
 concrete=move || { scalar.get() }
 assert(concrete()==42 && concrete()==42)

 payload=box.new(str.buf_from("one"))
 erased OwnedFn() bool uses alloc=move || { payload.as_ref().as_str()=="one" }
 assert(erased() && erased())

 leaf=box.new(CapturedNode{id=1})
 root=box.new(CapturedNode{id=2 next=leaf})
 recursive=move || { root.as_ref().id }
 assert(recursive()==2 && recursive()==2)
'''


def check_move_body(exe, source, env):
    # A missing delimiter must not turn the enclosing function into a fallible one.
    valid = """read(n uint) uint!Missing: n
apply(f OwnedFn(uint) bool!Missing) bool!Missing uses alloc: f(2)?
first() bool uses alloc: apply(move |n|: 0 < read(n)? < 4) !_: false
second() bool uses alloc:
 f OwnedFn() bool!Missing=move ||: read(2)?==2 || false
 f() !_: false
main() uses alloc:
 move=1
 n=2
 assert((move |n| 4)==7 && first() && second())
"""
    source.write_text(valid, encoding="utf-8")
    command = [exe, "check", "--json", "--no-cache"]
    subprocess.run([*command, source], cwd=ROOT, env=env, check=True, capture_output=True, timeout=15)
    broken = valid.replace("|:", "|").encode()
    source.write_bytes(broken)
    expected = [("E108", i, line.index("move") + 1) for i, line in enumerate(valid.splitlines(), 1) if "|:" in line]
    for mode in (["--dry-run"], []):
        result = subprocess.run([*command, "--fix", *mode, source], cwd=ROOT, env=env,
                                capture_output=True, timeout=15)
        report = json.loads(result.stdout)
        if result.returncode != 1 or report.get("edits") or source.read_bytes() != broken:
            raise SystemExit(f"{exe} unexpectedly edited a call after a missing closure delimiter")
        errors = report["errors"]
        locations = [(e["code"], e["line"], e["col"]) for e in errors]
        if locations != expected or any("after the closing '|'" not in e["msg"] for e in errors):
            raise SystemExit(f"{exe} expected only move closure diagnostics at {expected}, got {locations}")


def check_result_signatures(exe, source, env):
    result = subprocess.run([exe, "sigs", source], cwd=ROOT, env=env,
                            text=True, capture_output=True, timeout=15)
    assert result.returncode == 0 and not result.stderr, result
    expected = {
        "pair(cb OwnedFn() uint uses alloc) (OwnedFn() uint uses alloc, uint)!absent uses io",
        "bare(cb OwnedFn() uint uses alloc) (OwnedFn() uint uses alloc)!absent uses io",
        "nested(cb OwnedFn() uint) ((OwnedFn() uint, uint), uint)",
        "infer(cb OwnedFn() uint) (OwnedFn() uint, uint)",
        "joined<T>(cb OwnedFn() uint, value T) (OwnedFn() uint, T)",
    }
    missing = expected.difference(result.stdout.splitlines())
    assert not missing, (exe, sorted(missing), result.stdout)


def write_wide(directory: Path) -> Path:
    # The generated invoke method forwards more arguments than the shared positional map holds.
    types = ",".join(["uint"] * 65)
    names = ",".join(f"x{i}" for i in range(65))
    values = ",".join(map(str, range(65)))
    source = directory / "wide.qq"
    source.write_text(f"""main() uses alloc panic:
 f OwnedFn({types}) uint=move |{names}| {{ x63*100+x64 }}
 assert(f({values})==6364)
""", encoding="utf-8")
    return source


def check_wide(qq: Path, source: Path, wasmtime: Path | None = None) -> None:
    from direct_host import direct_runner
    from direct_linux import TARGETS
    from test_verify_programs import WASI, Sample, verify
    from verify_receipts import build_probe

    probe = build_probe(qq, ROOT, source.parent, os.environ,
                        direct=direct_runner("x86_64-linux", ROOT) == ())
    for target in (WASI,) if wasmtime is not None else TARGETS:
        proof, _ = verify(qq, source, target, samples=(Sample(()),), wasmtime=wasmtime, probe=probe)
        print(f"PASS {target} wide closure with {proof['verified_instructions']} verified instructions")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    run = parser.add_mutually_exclusive_group()
    run.add_argument("--run-linux", action="store_true", help="also verify and execute the wide closure on Linux")
    run.add_argument("--run-wasi", type=Path, metavar="WASMTIME",
                     help="only verify and execute the wide closure on WASI")
    args = parser.parse_args()
    if not __debug__:
        parser.error("closure checks require Python assertions")
    wasmtime = args.run_wasi.resolve() if args.run_wasi is not None else None
    if wasmtime is not None and not (wasmtime.is_file() and os.access(wasmtime, os.X_OK)):
        parser.error("--run-wasi requires the path to a Wasmtime executable")
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    env = os.environ
    with tempfile.TemporaryDirectory(prefix="qq-move-closure-") as temp:
        directory = Path(temp)
        wide = write_wide(directory)
        if wasmtime is not None:
            check_wide(qq, wide, wasmtime)
            return
        signatures = directory / "signatures.qq"
        signatures.write_text(
            "type ProbeError = absent\n"
            "pair(cb OwnedFn() uint uses alloc) (OwnedFn() uint uses alloc, uint)!ProbeError uses io: (cb, 0)\n"
            "bare(cb OwnedFn() uint uses alloc) (OwnedFn() uint uses alloc)!ProbeError uses io: cb\n"
            "nested(cb OwnedFn() uint) ((OwnedFn() uint, uint), uint): ((cb, 0), 0)\n"
            "infer(cb OwnedFn() uint): (cb, 1)\n"
            "joined<T>(cb OwnedFn() uint, value T) (OwnedFn() uint, T): (cb, value)\n",
            encoding="utf-8",
        )
        for exe in (qqc, qq):
            check_result_signatures(exe, signatures, env)
            check_move_body(exe, directory / "move_body.qq", env)
        for name, code, hint, text in CASES:
            source = directory / f"{name}.qq"
            source.write_text(text, encoding="utf-8")
            results = []
            for exe in (qqc, qq):
                result = subprocess.run([exe, "check", "--json", source], cwd=ROOT, env=env,
                                        text=True, capture_output=True, timeout=30)
                if result.returncode != 1:
                    raise SystemExit(f"{exe.name} {name} unexpectedly returned {result.returncode}\n{result.stdout}{result.stderr}")
                errors = json.loads(result.stdout)["errors"]
                codes = [e["code"] for e in errors]
                if codes != [code] or hint not in errors[0]["msg"]:
                    raise SystemExit(f"{exe.name} {name} unexpected diagnostics {errors}")
                results.append([(e["code"], e["line"], e["col"], e["msg"]) for e in errors])
            if results[0] != results[1]:
                raise SystemExit(f"{name} compiler mismatch {results}")
        (directory / "flags.qq").write_text("move=false\n", encoding="utf-8")
        # Speculatively parsing each array index as a type used to reparse the nested expression.
        index = "move | a[" * 32 + "0" + "]" * 32
        nested = f'\ntest "nested indexes":\n move=0\n a=[0]\n assert(({index})==0)\n'
        (directory / "valid.qq").write_text(VALID + nested, encoding="utf-8")
        (directory / "imported.qq").write_text('import flags.*\ntest "imported": assert(move || true)\n', encoding="utf-8")
        for exe in (qqc, qq):
            subprocess.run([exe, "run", "--release", "-t", "native", wide], cwd=ROOT, env=env, check=True, timeout=60)
            for name in ("valid.qq", "imported.qq"):
                subprocess.run([exe, "test", "-t", "interp", directory / name], cwd=ROOT, env=env, check=True, timeout=60)
        if args.run_linux:
            check_wide(qq, wide)
    print("PASS owned closure diagnostics and contextual move operators in both compilers")


if __name__ == "__main__":
    main()
