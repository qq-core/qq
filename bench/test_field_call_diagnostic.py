"""Check field calls, exact diagnostics, and the suggested reads in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def field(ty="uint"):
    return f"cannot call value of type '{ty}' (read the field without '()')"


CASES = (
    ("vec", "import std/vec\nmain() uses alloc:\n v=vec.new<uint>()\n _=v.len()\n",
     (4, 4, "E110", field())),
    ("record", "struct Counter: count uint\nread(v Counter) uint: v.count()\n",
     (2, 23, "E110", field())),
    ("str", 'main():\n s="ab"\n _=s.len()\n',
     (3, 4, "E110", field())),
    ("array", "main():\n a uint[2]=[1,2]\n _=a.len()\n",
     (3, 4, "E110", field())),
    ("slice", "read(s const []uint) uint: s.len()\n",
     (1, 28, "E110", field())),
    ("tuple", "read(v (uint,bool)) uint: (v.0)()\n",
     (1, 27, "E110", field())),
    ("pointer", 'main() uses mem:\n s="ab"\n _=s.ptr()\n',
     (3, 4, "E110", field("const *byte"))),
    ("value_arg", "struct Counter: count uint\nread(v Counter) uint: v.count(1)\n",
     (2, 23, "E110", "cannot call value of type 'uint'")),
    ("type_arg", "struct Counter: count uint\nread(v Counter) uint: v.count<uint>()\n",
     (2, 23, "E110", "cannot call value of type 'uint'")),
    ("builtin_value_arg", 'read() uint: "ab".len(3)\n',
     (1, 14, "E110", "cannot call value of type 'uint'")),
    ("builtin_type_arg", 'read() uint: "ab".len<uint>()\n',
     (1, 19, "E109", "type 'str' has no method 'len'")),
    ("local", "read(n uint) uint: n()\n",
     (1, 20, "E110", "cannot call value of type 'uint'")),
)

REPAIR = """import std/vec

struct Counter: count uint
Counter.len() uint: count

struct Listener: len fn() uint
one() uint: 1
direct() fn() uint: (|| one)()

main() uses alloc mem:
 v=vec.new<uint>()
 s="ab"
 a uint[2]=[1,2]
 _=s.ptr
 m=Counter{1}
 listener=Listener{one}
 assert(direct()()==1)
 assert(v.len==0 && s.len==2 && a.len==2 && a[..].len==2)
 assert(m.count==1 && m.len()==1 && listener.len()==1 && (m.count,false).0==1)
"""


def method_cases(scratch):
    record = """struct Item: n uint
Item.close(): n=0
Item.clone() uint: n
"""
    generic = """struct Item<T>: n T
Item<T>.paint() void: _=n
Item<T>.point() T: n
"""
    enum = """enum Item<T>: One(T), Two
Item<T>.paint() void: _=1
Item<T>.point() uint: 1
"""
    scalar = """struct Item: n uint
Item.paint() void: _=n
Item.point() bool: true
f(x Item) uint: x.pint()
"""
    text = scalar.replace("bool: true", "uint: n").replace(") uint: x.pint()", ") str: x.pint()")
    opt = scalar.replace("bool: true", "?uint: n").replace("void: _=n", "bool: true")
    factory = """struct Item: n uint
one() uint: 1
Item.point() fn() uint: one
"""
    wrapped = factory.replace("fn()", "?fn()")
    nested = """struct Item: n uint
one() ?uint: 1
Item.point() fn() ?uint: one
f(x Item) uint: x.piont()() ?? 0
"""
    fallback = opt.replace("bool: true", "?byte: 1").replace("?uint: n", "uint: n").strip() + " ?? 0\n"
    local = fallback.replace("x Item", "x Item,y uint").replace("?? 0", "?? y")
    chained = fallback.replace("?byte: 1", "? ?byte: 1").replace("point() uint", "point() ?uint")
    chained = chained.replace("uint: x.pint()", "?uint: x.pint()?")
    checked = fallback.replace("?byte: 1", "?byte!oops: fail oops").replace("uint: x.pint()", "uint!oops: x.pint()?")
    effect = fallback.replace("?byte: 1", "?byte uses io: 1").replace("uint: x.pint()", "uint uses io: x.pint()")
    trusted = effect.replace(" uses io: x.pint() ?? 0", ": trust { x.pint() ?? 0 }")
    payload = checked.replace("!oops", "!oops(byte)").replace("fail oops", "fail oops(1)")
    layers = """struct Item<T>: n T
Item<T>.paint() ? ?T: n
Item<T>.point() ?str: "a"
f(x Item<byte>,y byte) ?byte { return x.pint() ?? y }
"""
    word = fallback.replace("?byte: 1", '?str: "a"').replace("uint: x.pint() ?? 0", 'str: x.pint() ?? "b"')
    decimal = fallback.replace("?byte: 1", "?f32: 1.5").replace("uint: x.pint() ?? 0", "f64: x.pint() ?? 0.5")
    lifted = opt.replace(") uint:", ") ?uint:")
    suffix = "f(x Item<uint>) uint: x.pint()\n"
    params = """struct Item: n uint
Item.paint(a uint) bool: true
Item.point(a str) uint: n
f(x Item) uint: x.pint(1)
"""
    views = """struct Row: n uint
Row.paint(a bool) uint: n
Row.point(a bytes) uint: n
f(x Row,v byte[2][2]):
 for a in v: _=x.pint(a)
"""
    bounded = params.replace("a str", "a byte")
    positional = params.replace("bool: true", "uint: n")
    args = generic.replace("point()", "point(a T)") + suffix.replace("pint()", "pint(a=1)")
    inferred_error = generic.replace("void: _=n", "T: fail oops(n)").replace("T: n", "T uses io: n")
    coalesce = generic.replace("T: n", "?T: n") + suffix.rstrip() + " ?? 0\n"
    required = enum.replace("point()", "point(n uint)")
    named = required.replace("n uint)", "a uint,v uint=1)")
    fields = """struct A: first uint
struct B: second uint
struct Item: n uint
Item.point(use _ *A,use _ *B) uint: first+second
f(x Item,a *A,b *B) uint: x.pint"""
    inferred = generic.replace("paint() void:", "paint():")
    cached = """enum Item<T>: One(T), Two
Item<T>.paint<A,B>(a A,b B): a
f(x Item<uint>) uint { _=x.paint<uint,bool>(1,true); return x.piant<uint,bool>(1,true) }
"""
    uncertain = inferred.replace("paint(): _=n", "paint(): n")
    owner = """import std/str
struct Item: n uint
Item.paint(b *str.Buf) void: _=b
Item.point(b *str.Buf) *str.Buf: b
len(s str) uint: s.len
f(x Item,b *str.Buf) uint: len(x.pint(b))
"""
    implicit = """struct Item: n uint
Item.paint(v bool) bool: v
Item.point<T>(v T) T: v
f(x Item,y bool) uint: x.pint(y)
"""
    shadow = implicit.replace("v bool", "v uint").replace("bool: v", "uint: v")
    shadow = shadow.replace("y bool", "y uint").replace("T", "bool")
    poly = "struct Item: n uint\nItem.paint<T>(v T) void: _=v\n"
    (scratch / "factory.qq").write_text(
        "struct _Item<T>: n T\n_Item<T>.point() T: n\nget() _Item<uint>: _Item<uint>{1}\n"
        "warm() uint: get().point()\n_Item<T>._paint(): _=n\n", encoding="utf-8"
    )
    child = scratch / "child"
    child.mkdir()
    restricted = "pkg struct Item<T>: n T\nItem<T>.point() T: n\nget() Item<uint>: Item<uint>{1}\n"
    (child / "cold.qq").write_text(restricted, encoding="utf-8")
    (child / "warm.qq").write_text(restricted + "warm() uint: get().point()\n", encoding="utf-8")
    cases = (
        ("import std/str\nimport std/sync\n"
         "send(ch *sync.Chan<str.Buf>, b str.Buf) bool uses alloc sync: ch.send(b.cleer())\n", "cleer", None),
        (record + "f(x Item) uint: x.cloe()\n", "cloe", "clone"),
        (record + "f(x Item): x.clsoe()\n", "clsoe", "close"),
        (record + "f(x Item): x.cloe()\n", "cloe", None),
        (record + "f(x Item) void: _=x.clsoe()\n", "clsoe", "close"),
        (record + "f(x Item) void: _=if true: x.clone() else: x.clsoe()\n", "clsoe", None),
        (scalar, "pint", None),
        (text, "pint", None),
        (owner, "pint", "point"),
        (text.replace("n uint", "n bytes").replace("uint: n", "bytes: n"), "pint", "point"),
        (generic + suffix.replace(") uint:", ") str:"), "pint", None),
        (generic + suffix.replace("<uint>) uint:", "<bytes>) str:"), "pint", "point"),
        (scalar.replace("bool: true", "byte: 1"), "pint", "point"),
        (scalar.replace("void: _=n", "uint: n"), "pint", "paint"),
        (generic + suffix.replace("Item<uint>", "Item<bool>"), "pint", None),
        (generic.replace("Item<T>.", "Item.") + suffix.replace("Item<uint>", "Item<bool>"), "pint", None),
        (generic.replace("T: n", "?T: n") + suffix, "pint", None),
        (generic.replace("T: n", "?T: n") + suffix.replace(") uint:", ") ?uint:"), "pint", "point"),
        (inferred_error + suffix, "pint", None),
        (coalesce, "pint", "point"),
        (coalesce.replace("void: _=n", "void: fail oops(n)"), "pint", "point"),
        (coalesce.replace("void: _=n", "?T: fail oops(n)"), "pint", None),
        (views, "pint", None),
        (views.replace("a bytes", "a []byte"), "pint", None),
        (views.replace("a bytes", "a str"), "pint", "point"),
        (views.replace("][2]):", "][2]) uses mem:"), "pint", "point"),
        (views.replace("_=x.pint(a)", "trust { _=x.pint(a) }"), "pint", "point"),
        (views.split("v byte")[0] + "a byte[2]): _=x.pint(a)\n", "pint", "point"),
        (positional.replace("pint(1)", "pint(1 as uint)"), "pint", "paint"),
        (positional.replace("pint(1)", "pint(1 as int)"), "pint", None),
        (params, "pint", None),
        (positional, "pint", "paint"),
        (positional.replace("pint(1)", 'pint("a")'), "pint", "point"),
        (positional.replace("x Item", "x Item,y str").replace("pint(1)", "pint(y)"), "pint", "point"),
        (bounded.replace("pint(1)", "pint(255)"), "pint", "point"),
        (bounded.replace("pint(1)", "pint(256)"), "pint", None),
        (bounded.replace("pint(1)", "pint(-1)"), "pint", None),
        (bounded.replace("a byte", "a int").replace("pint(1)", "pint(-1)"), "pint", "point"),
        (args, "pint", "point"),
        (args.replace("a=1", "a=false"), "pint", None),
        (args.replace("a T", "a ?T").replace("a=1", "a=none"), "pint", "point"),
        (args.replace("point(a T)", "point<A>(a A)").replace("pint(a=1)", "pint<bool>(a=1)"), "pint", None),
        (args.replace("point(a T)", "point<A>(a A)").replace("pint(a=1)", "pint<bool>(a=true)"), "pint", "point"),
        (nested, "piont", "point"),
        (factory + "f(x Item,b bool) uint: (if b: x.piont() else: one)()\n", "piont", "point"),
        (wrapped + "f(x Item) ?uint: x.piont()?()\n", "piont", "point"),
        (wrapped + "f(x Item,other fn() uint) uint: (x.piont() ?? other)()\n", "piont", "point"),
        (nested.replace("fn()", "?fn()").replace("uint: x.piont()()", "?uint: x.piont()?()"), "piont", "point"),
        (scalar.replace("uint: x.pint()", "void: x.piant()?"), "piant", "paint"),
        (fallback, "pint", "paint"),
        (chained, "pint", "paint"),
        (chained.replace("?? 0", "?? 256"), "pint", None),
        (chained.replace("?uint: x", "uint: x"), "pint", None),
        (checked, "pint", "paint"),
        (checked.replace("uint!oops", "uint!other"), "pint", None),
        (checked.replace("uint!oops", "uint!oops(byte)"), "pint", None),
        (checked.replace("uint!oops: x.pint()? ?? 0", "?byte!oops: x.pint()"), "pint", None),
        (effect, "pint", "paint"),
        (effect.replace("uint uses io", "uint uses mem"), "pint", None),
        (effect.replace("f(x Item) uint uses io", "_f(x Item) uint"), "pint", "paint"),
        (layers, "pint", "paint"),
        (layers.replace("return x", "_=x.paint(); return x"), "pint", "paint"),
        (layers.replace("y byte", "y ?byte"), "pint", "paint"),
        (layers.replace("y byte", "y ?uint"), "pint", None),
        (layers.replace("? ?T:", "? ?T uses io:"), "pint", None),
        (payload, "pint", "paint"),
        (payload.replace("uint!oops(byte)", "uint!oops(uint)"), "pint", None),
        (trusted, "pint", None),
        (trusted.replace("uses io", "uses mem"), "pint", "paint"),
        (layers.replace("? ?T: n", "? ?T: fail oops(n)"), "pint", None),
        (word, "pint", "paint"),
        (word.replace('?? "b"', "?? true"), "pint", None),
        (decimal, "pint", "paint"),
        (fallback.replace("?? 0", "?? 'a'"), "pint", "paint"),
        (fallback.replace("?? 0", '?? "b"'), "pint", None),
        (local, "pint", None),
        (local.replace("y uint", "y byte"), "pint", "paint"),
        (fallback.replace("?? 0", "?? 256"), "pint", None),
        (fallback.replace("?? 0", "?? 255"), "pint", "paint"),
        (fallback.replace(") uint: x.pint", "): x.pint"), "pint", "paint"),
        (fallback.replace("?byte: 1", "?bool: true"), "pint", None),
        (opt.replace("x.pint()", "x.pint()?"), "pint", None),
        (opt, "pint", None),
        (lifted, "pint", "point"),
        (lifted.replace("?uint: n", "?byte: 1"), "pint", None),
        (lifted.replace(": x.pint()", " { y uint=x.pint()?; return y }"), "pint", "point"),
        (generic.replace("T: n", "bool: true") + suffix, "pint", None),
        (enum + suffix.replace(") uint:", ") bool:"), "pint", None),
        (poly + "Item.point<T>(v T) T: v\nf(x Item) uint: x.pint<bool>(true)\n", "pint", None),
        (implicit, "pint", None),
        (shadow, "pint", None),
        (shadow.replace("pint(y)", "pint<uint>(y)"), "pint", "point"),
        (uncertain + suffix, "pint", None),
        (generic + "f(x Item<uint>) ?uint: x.pint()\n", "pint", "point"),
        (inferred + "f(x Item<uint>) uint { x.paint(); return x.pint() }\n", "pint", "point"),
        (inferred + "f(x Item<uint>) uint: x.piant()\n", "piant", None),
        (inferred.replace("point() T:", "point():") +
         "f(x Item<uint>) uint { _=x.point(); return x.piont() }\n", "piont", "point"),
        (cached, "piant", "paint"),
        (cached.replace("paint<uint,bool>(1,true)", "paint<bool,uint>(true,1)"), "piant", None),
        (uncertain.replace("point() T: n", "point() bool: true") + suffix, "pint", None),
        (uncertain.replace("paint()", "paint(a uint)") + suffix, "pint", "point"),
        (fields + "(a,_=b)\n", "pint", None),
        (fields + "(_=a,b)\n", "pint", "point"),
        (enum + suffix, "pint", "point"),
        (required + suffix, "pint", None),
        (named + suffix.replace("pint()", "pint(v=1)"), "pint", None),
        (named + suffix.replace("pint()", "pint(a=1)"), "pint", "point"),
        (named + suffix.replace("pint()", "pint(v=1,a=2)"), "pint", "point"),
        (named + suffix.replace("pint()", "pint(1,a=2)"), "pint", None),
        (required.replace("n uint)", "n uint=1)") + suffix, "pint", "point"),
        (record + "f(x Item) uint: x.cloe(2)\n", "cloe", None),
        (poly + "f(x Item) uint: x.piant<uint>(1)\n", "piant", None),
        (poly + "f(x Item) uint: x.piant<Missing>(1)\n", "piant", None, ("E102", 3, 17, None)),
        (poly + "f(x Item): x.piant<uint>(1)\n", "piant", "paint"),
        (poly + "Item.point(v uint) uint: v\nf(x Item) uint: x.pint<uint>(1)\n", "pint", None),
        (poly + "Item.point<T>(v T) T: v\nf(x Item) uint: x.pint<uint>(1)\n", "pint", "point"),
        (poly.replace(" void:", ":") +
         "f(x Item) uint { x.paint<uint>(1); return x.piant<uint>(1) }\n", "piant", None),
        (poly.replace(" void:", ":") +
         "f(x Item,v uint) uint { x.paint(v); return x.piant(v) }\n", "piant", None),
        ("import factory\nf() uint: factory.get().pint()\n", "pint", "point"),
        ("import factory\nf(): factory.get()._piant()\n", "_piant", None),
        ("import child/cold\nf() uint: cold.get().pint()\n", "pint", None),
        ("import child/warm\nf() uint: warm.get().pint()\n", "pint", None),
    )
    return cases


def method_suggestion_results(exes, scratch, run):
    path = scratch / "method.qq"
    cases = method_cases(scratch)
    for text, typo, fix, *prior in cases:
        raw = text.encode()
        at = raw.rindex(typo.encode())
        line = raw[:at].count(b"\n") + 1
        col = at - raw.rfind(b"\n", 0, at)
        expected = {"p": [at, at + len(typo)], "s": fix} if fix else None
        for flags in ((), ("--safety-cfg-shadow",), ("--safety-cfg-cutover",)):
            for exe in exes:
                log = "Safety CFG shadow passed\n" if flags == ("--safety-cfg-shadow",) and exe == exes[0] else ""
                path.write_bytes(raw)
                cmd = (exe, "check", "--json", *flags, path.name)
                code, out, err = run(*cmd)
                rows = json.loads(out)["errors"]
                actual = [(r["code"], r["line"], r["col"], r.get("suggest")) for r in rows]
                if code != 1 or err != log or actual != [*prior, ("E109", line, col, expected)]:
                    raise AssertionError((exe, flags, text, expected, rows, err))
                if fix:
                    path.write_bytes(raw[:at] + fix.encode() + raw[at + len(typo):])
                    code, out, err = run(*cmd)
                    if code or err != log or not json.loads(out)["ok"]:
                        raise AssertionError((exe, flags, text, fix, out, err))
    print(f"PASS {len(cases)} method suggestions in both compilers and all three modes")


def verify(exes, scratch, std):
    options = dict(cwd=scratch, capture_output=True, text=True, timeout=60,
                   env=dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1"))

    def run(exe, *args):
        result = subprocess.run([str(exe), *args], **options)
        return result.returncode, result.stdout, result.stderr

    method_suggestion_results(exes, scratch, run)
    for name, source, expected in CASES:
        filename = f"{name}.qq"
        (scratch / filename).write_text(source, encoding="utf-8")
        for flags in ((), ("--safety-cfg-cutover",)):
            results = [run(exe, "check", "--json", *flags, filename) for exe in exes]
            assert all(result == results[0] for result in results), (name, flags, results)
            status, stdout, stderr = results[0]
            data = json.loads(stdout)
            rows = [(d["line"], d["col"], d["code"], d["msg"]) for d in data["errors"]]
            assert (status, stderr, data["ok"], rows) == (1, "", False, [expected]), (name, flags, rows)
            results = [run(exe, "check", "--compact", *flags, filename) for exe in exes]
            assert all(result == results[0] for result in results), (name, flags, results)
            assert results[0][0] == 1 and expected[-1] in "".join(results[0][1:]), (name, flags, results)

    (scratch / "api.qq").write_text("struct R: n,_n uint\nstruct Outer: _r R\n", encoding="utf-8")
    (scratch / "hidden.qq").write_text(
        "import api\nf(v api.R) uint: v._n()\ng(v api.Outer) uint: v._r.n()\n", encoding="utf-8"
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        results = [run(exe, "check", "--json", *flags, "hidden.qq") for exe in exes]
        assert all(result == results[0] for result in results), (flags, results)
        status, stdout, stderr = results[0]
        data = json.loads(stdout)
        rows = [(d["line"], d["code"], d["msg"]) for d in data["errors"]]
        assert (status, stderr, data["ok"], rows) == (1, "", False, [
            (2, "E113", "'_n' is private to module 'api'"),
            (2, "E110", "cannot call value of type 'uint'"),
            (3, "E113", "'_r' is private to module 'api'"),
            (3, "E110", "cannot call value of type 'uint'"),
        ]), (flags, results)

    for module in ("left", "right"):
        (scratch / f"{module}.qq").write_text("enum E: ok(uint), empty\ncount() uint: 1\n", encoding="utf-8")
    (scratch / "calls.qq").write_text(
        "_f(x uint) uint: x\n_g<T>(x uint) uint: x\nstruct R: _cb fn() uint\nR._read() uint: 1\n"
        "R._id<T>(x T) T: x\n", encoding="utf-8"
    )
    (scratch / "alias.qq").write_text(
        "import left.*\nimport right.*\nimport calls as E\nmain():\n"
        " _=(E._f)<Missing>(1)\n _=E._g<Missing>(1)\n _=(E._g<Missing>)(1)\n"
        " _=((count))()\ncheck(r E.R):\n _=(r._read)()\n _=(r._id)<uint>(1)\n _=(r._cb)()\n",
        encoding="utf-8"
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        results = [run(exe, "check", "--json", *flags, "alias.qq") for exe in exes]
        if any(result != results[0] for result in results):
            raise AssertionError((flags, results))
        status, stdout, stderr = results[0]
        data = json.loads(stdout)
        rows = [(d["line"], d["col"], d["code"]) for d in data["errors"]]
        if (status, stderr, data["ok"], rows) != (1, "", False, [
            (5, 4, "E102"), (5, 4, "E111"), (5, 4, "E113"),
            (6, 4, "E113"), (6, 4, "E102"),
            (7, 5, "E102"), (7, 5, "E113"),
            (8, 4, "E118"), (10, 4, "E113"), (11, 4, "E113"), (12, 7, "E113"),
        ]):
            raise AssertionError((flags, results))

    (scratch / "shapes.qq").write_text("struct E: x uint\n", encoding="utf-8")
    (scratch / "sizes.qq").write_text("size() uint: 9\n", encoding="utf-8")
    (scratch / "calls_and_properties.qq").write_text(
        "import shapes.*\nimport sizes as E\nmain() uint: E.size()+E.size\n", encoding="utf-8"
    )
    for exe in exes:
        result = run(exe, "run", "-t", "interp", "calls_and_properties.qq")
        if result != (17, "", ""):
            raise AssertionError((exe, result))

    (scratch / "plain.qq").write_text("enum E: ok(uint), empty\nE.kind() uint: 11\n", encoding="utf-8")
    (scratch / "generic.qq").write_text("enum E<T>: ok(T), pick(T)\nE<T>.kind() uint: 17\n", encoding="utf-8")
    imports = "import plain.*\nimport generic.*\n"
    (scratch / "priority.qq").write_text(
        imports + "main() uint: 2*E.ok(1).kind()+generic.E<uint>.ok(1).kind()\n", encoding="utf-8"
    )
    (scratch / "missing.qq").write_text(
        imports + "main():\n _=E.bad(absent)\n _=E.pick<uint>(true)\n", encoding="utf-8"
    )
    for exe in exes:
        result = run(exe, "run", "-t", "interp", "priority.qq")
        if result != (39, "", ""):
            raise AssertionError((exe, result))
    for flags in ((), ("--safety-cfg-cutover",)):
        results = [run(exe, "check", "--json", *flags, "missing.qq") for exe in exes]
        if any(result != results[0] for result in results):
            raise AssertionError((flags, results))
        status, stdout, stderr = results[0]
        rows = [(d["code"], d["line"], d["col"]) for d in json.loads(stdout)["errors"]]
        if (status, stderr, rows) != (1, "", [("E107", 4, 6), ("E108", 4, 10), ("E107", 5, 6)]):
            raise AssertionError(results)

    (scratch / "ptr_effect.qq").write_text('main(): _="x".ptr()\n', encoding="utf-8")
    for flags in ((), ("--safety-cfg-cutover",)):
        results = [run(exe, "check", "--json", *flags, "ptr_effect.qq") for exe in exes]
        assert all(result == results[0] for result in results), (flags, results)
        status, stdout, stderr = results[0]
        data = json.loads(stdout)
        rows = [(d["code"], d["msg"]) for d in data["errors"]]
        assert (status, stderr, data["ok"], rows) == (1, "", False, [
            ("E110", field("const *byte")),
            ("E105", "function 'main' performs undeclared effect(s): mem"),
        ]), (flags, results)
        assert data["errors"][1]["origin"] == {
            "file": "ptr_effect.qq", "line": 1, "col": 11,
            "reason": "accessing raw '.ptr' requires mem", "chain": ["main"],
        }, (flags, data)

    (scratch / "repair.qq").write_text(REPAIR, encoding="utf-8")
    for exe in exes:
        for flags in ((), ("--safety-cfg-cutover",)):
            result = run(exe, "check", "--json", *flags, "repair.qq")
            assert result[0] == 0 and json.loads(result[1])["ok"], (exe, flags, result)
        result = run(exe, "run", "-t", "interp", "repair.qq")
        assert result == (0, "", ""), (exe, result)
    print(f"PASS {len(CASES)} field call cases in JSON and compact, plus valid reads and calls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-field-call-") as temporary:
        verify((args.stage0.resolve(), args.selfhost.resolve()), Path(temporary), args.std.resolve())


if __name__ == "__main__":
    main()
