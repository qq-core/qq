#!/usr/bin/env python3
"""Check type parameter names and the source names of specialized calls."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
EXPLICIT = """struct BadRecord<T,^T,^T>: val T
packed struct BadPacked<Q,^Q>: val Q
@non_exhaustive
enum BadEnum<X,^X>: Empty, Item(X)
identity<N,^N,>(x N) N: x
fn! checked<F,^F>(x F) F: x
fn space<T ^T>(): return
placeholder<_,^_>(): return
struct Pair<T,U>: first T, second U
Pair<A,^A>.receiver_dup(): return
Pair<A,B>.method_dup<C,^C>(): return
Pair<A,B>.shadow<^A,^A>(): return
"""

GOOD = """Box.keep<U>(x T,y U) U: y
struct Box<T>: value T
enum Tag<T>: Empty, Item(T)
Tag.keep<U>(x T,y U) U: y
struct Pair<T,U>: a T,b U
Pair<A,B,>.pick<T,U,>(a A,b B,x T,y U) T: x
struct Plain: value uint
Plain.pick<T>(x T) T: x
main() uses panic:
 box=Box<uint>{7}
 tag=Tag<uint>.Item(5)
 pair=Pair<uint,uint>{3,4}
 plain=Plain{6}
 assert(box.keep(9,true))
 assert(tag.keep(8,"ok")=="ok")
 assert(pair.pick(1,2,"split",3)=="split")
 assert(plain.pick(9)==9)
"""


def explicit(marked):
    lines, expected = [], []
    for number, marked_line in enumerate(marked.splitlines(), 1):
        line = marked_line.replace("^", "")
        lines.append(line)
        for offset, marker in enumerate(re.finditer(r"\^([A-Za-z_][A-Za-z_0-9]*)", marked_line)):
            expected.append(("E118", number, marker.start() + 1 - offset,
                             f"duplicate type parameter '{marker[1]}'"))
    return "\n".join(lines) + "\n", expected


def inherited(source, line, name):
    return source, [("E118", line, 1,
                     f"type parameter '{name}' already belongs to the receiver. Rename the method type parameter")]


def cases():
    yield "explicit_names", *explicit(EXPLICIT)
    yield "inconsistent_binding", *explicit("""fn choose<T,^T>() T: 7
main():
 value byte=choose<uint,byte>()
 _=value
""")
    yield "malformed_next", "fn broken<T,T(x T) T: x\nfn later<U,U>(): return\n", [
        ("E011", 1, 14, "expected type parameter, found '('"),
        ("E011", 1, 18, "expected type parameter, found ')'"),
        ("E011", 1, 21, "expected type parameter, found ':'"),
        ("E010", 1, 24, "expected `>`, found newline"),
        ("E010", 1, 24, "expected `(`, found newline"),
        ("E010", 1, 24, "expected `)`, found newline"),
        ("E010", 1, 24, "expected `:` or `{`, found newline"),
        ("E118", 2, 12, "duplicate type parameter 'U'"),
    ]
    yield "malformed_closed", "struct Broken<T,,T>: value T\nstruct Later<U,U>: value U\n", [
        ("E011", 1, 17, "expected type parameter, found ','"),
        ("E118", 2, 16, "duplicate type parameter 'U'"),
    ]
    yield "malformed_receiver", """struct Pair<A,B>: value A
fn Pair<A,,B>.pick<A>(): return
fn Pair<A,,B>.repeat<U,U>(): return
fn later<W,W>(): return
""", [
        ("E011", 2, 11, "expected type parameter, found ','"),
        ("E011", 3, 11, "expected type parameter, found ','"),
        ("E118", 3, 24, "duplicate type parameter 'U'"),
        ("E118", 4, 12, "duplicate type parameter 'W'"),
    ]
    yield "inherited_struct", *inherited("struct Box<T>: value T\nBox.keep<T>(x T) T: x\n", 2, "T")
    yield "inherited_enum", *inherited("Tag.keep<U>(x U) U: x\nenum Tag<T,U>: Empty, Item(T,U)\n", 1, "U")
    yield "empty_receiver", *inherited("struct Box<T>: value T\nfn Box<>.keep<T>(x T) T: x\n", 2, "T")
    # Both lookup paths must report receiver aliases and local repeats in token order.
    mixed = "struct Pair<T0,T1,T2,T3,T4,T5,T6,T7>: value T0\n"
    aliases = ",".join(f"A{i}" for i in range(8))
    for count in (5, 6):
        distinct = ",".join(f"U{i}" for i in range(count))
        total = 8 + count + 3
        mixed += f"Pair<{aliases}>.pick{total}<^A7,{distinct},^U0,^A0>(): return\n"
    yield "mixed_lookup", *explicit(mixed)
    names = ",".join(f"T{i}" for i in range(40))
    aliases = ",".join(f"A{i}" for i in range(40))
    head = f"struct Wide<{names}>: value T0\n"
    yield "wide_lists", *explicit(
        head + f"fn wide<{names},^T0,^T39>(): return\n"
        + f"Wide<{aliases}>.method<U,^A39,^U>(): return\n"
        + f"bare<{names},^T0,^T39,>(): return\n"
    )
    yield "wide_inheritance", *inherited(head + "Wide.pick<U,T39>(x U,y T39) U: x\n", 2, "T39")
    yield "wide_distinct", head + f"Wide<{aliases}>.pick<{names}>(): return\n", []
    yield "distinct_names", GOOD, []
    yield "named_arguments", """__lam_user<T>(a,b T) T: a
struct Row_u64<T>: value T
Row_u64<T>.__clos_pick<U>(a,b U) U: a
enum Resp<T>: pair(a T,b T), End
probe(r Row_u64<uint>,x uint,y bool):
 _=__lam_user<uint>(b=x,x)
 _=r.__clos_pick<bool>(a=y,bad=y)
 _=r.__clos_pick(a=y,a=y)
 _=Resp<uint>.pair(a=x,bad=x)
""", [
        ("E121", 6, 25, "argument 2 already provided in call to '__lam_user'"),
        ("E121", 7, 32, "unknown named argument 'bad' in call to 'Row_u64.__clos_pick'"),
        ("E121", 8, 24, "duplicate named argument 'a' in call to 'Row_u64.__clos_pick'"),
        ("E121", 9, 28, "unknown named argument 'bad' in call to 'Resp.pair'"),
    ]
    yield "argument_count", """pick<T>(a,b T,c=2) T: a
struct Row<T>: value T
Row<T>.select<U>(a,b U,c=2) U: a
enum Resp<T>: pair(a T,b T), End
probe(r Row<uint>,x uint,y bool):
 _=pick<uint>(missing)
 _=pick(x,x,x,x)
 _=r.select<bool>(b=missing)
 _=Resp<uint>.pair(x)
 _=r.select<bool>(missing)
 _=r.select<bool>(y,y)
""", [
        ("E111", 6, 4, "'pick' expects at least 2 argument(s), got 1"),
        ("E108", 6, 15, "undefined identifier 'missing'"),
        ("E111", 7, 4, "'pick' expects 3 argument(s), got 4"),
        ("E108", 8, 21, "undefined identifier 'missing'"),
        ("E111", 8, 4, "missing required argument 'a' in call to 'Row.select'"),
        ("E111", 9, 4, "'Resp.pair' expects 2 argument(s), got 1"),
        ("E111", 10, 4, "'Row.select' expects at least 2 argument(s), got 1"),
        ("E108", 10, 19, "undefined identifier 'missing'"),
    ]
    yield "specialized_closure", """wrapper<T>(x T):
 f=move |a T| { x }
 _=f(bad=x)
 _=f()
probe(x uint): wrapper(x)
""", [
        ("E121", 3, 10, "unknown named argument 'bad' in call to 'closure'"),
        ("E111", 4, 4, "'closure' expects 1 argument(s), got 0"),
    ]
    # Both names are shortened in the generated specialization.
    big = "Big" + "0" * 4100
    yield "compact_labels", f"""struct {big}: x uint
struct Receiver_full_identifier<T>: a T
Receiver_full_identifier<T>.method_full_identifier<U>(a U) U: a
probe(x {big},r Receiver_full_identifier<{big}>):
 _=r.method_full_identifier(bad=x)
""", [
        ("E121", 5, 33, "unknown named argument 'bad' in call to 'Receiver_full_identifier.method_full_identifier'"),
    ]


def command(compiler, source, *args):
    return subprocess.run(
        [compiler, *args, source.name], cwd=source.parent,
        env=dict(os.environ, QQ_STD=str(ROOT / "std")), capture_output=True, text=True, timeout=20,
    )


def check(compiler, source, expected, flags):
    proc = command(compiler, source, "check", "--no-cache", "--json", *flags)
    wanted = [(source.name, *row) for row in expected]
    try:
        row = json.loads(proc.stdout)
        actual = [(e["file"], e["code"], e["line"], e["col"], e["msg"]) for e in row.get("errors", ())]
    except (ValueError, TypeError, AttributeError, KeyError):
        return f"expected JSON, got {proc.stdout!r} {proc.stderr!r}"
    if (proc.returncode, row.get("ok"), actual, proc.stderr) != (int(bool(expected)), not expected, wanted, ""):
        return f"expected {wanted!r}, got rc={proc.returncode} {actual!r} {proc.stderr!r}"
    return None


def main():
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    cli.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    opts = cli.parse_args()
    errors = []
    count = 0
    with tempfile.TemporaryDirectory(prefix="qq-generic-names-") as work:
        for name, text, expected in cases():
            path = Path(work) / (name + ".qq")
            path.write_text(text, encoding="utf-8")
            for label, compiler in (("Stage 0", opts.qqc.resolve()), ("Selfhost", opts.qq.resolve())):
                for flags in ((), ("--safety-cfg-cutover",)):
                    reason = check(compiler, path, expected, flags)
                    count += 1
                    if reason:
                        errors.append(f"{name} {label} {flags or 'ordinary'}: {reason}")
                if name == "distinct_names":
                    proc = command(compiler, path, "run", "-t", "interp")
                    if proc.returncode or proc.stdout or proc.stderr:
                        detail = f"rc={proc.returncode} {proc.stdout!r} {proc.stderr!r}"
                        errors.append(f"{name} {label} interpreter: {detail}")
    if errors:
        raise SystemExit("\n".join(errors))
    print(f"PASS {count} generic-name checks and both interpreter runs")


if __name__ == "__main__":
    main()
