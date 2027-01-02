#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep effects on the correct callable when printing generic signatures."""

import argparse
import json
import os
import re
from pathlib import Path
import subprocess
import tempfile

from query_session import session


CASES = {
    "outer": ("Fn() (Fn() uint) uses io", "Fn() (Fn() uint) uses io"),
    "inner": ("Fn() (Fn() uint uses io)", "Fn() Fn() uint uses io"),
    "both": ("Fn() (Fn() uint uses mem) uses io", "Fn() (Fn() uint uses mem) uses io"),
    "outer_wrapped": ("Fn() ([2]fn() ?Fn() uint) uses io", "Fn() ([2]fn() ?Fn() uint) uses io"),
    "inner_wrapped": ("Fn() [2]fn() ?Fn() uint uses io", "Fn() [2]fn() ?Fn() uint uses io"),
    "owned_outer": ("OwnedFn() (fn() uint) uses io", "OwnedFn() (fn() uint) uses io"),
    "fallible_inner": ("Fn() (?fn() uint!inner(uint)) uses io",
                       "Fn() (?fn() uint!inner(uint)) uses io"),
    "pure": ("Fn() (Fn() uint)", "Fn() Fn() uint"),
    "scalar": ("Fn() uint uses io", "Fn() uint uses io"),
}


def run(compiler, root, source, *flags):
    proc = subprocess.run([compiler, "sigs", "--no-std", *flags, source], cwd=root,
                          capture_output=True, text=True, timeout=20)
    if proc.returncode != 0 or proc.stderr:
        raise AssertionError((compiler, flags, proc))
    return proc.stdout


def verify(compiler, root):
    source = root / "nested" / "locations.qq"
    source.parent.mkdir(exist_ok=True)
    path = source.relative_to(root).as_posix()
    source.write_text("\nstruct Record: value uint\n\ntake(r Record) uint: r.value\n\nid<T>(arg T) T: arg\n")
    for flags in ((), ("--no-deps",)):
        plain = run(compiler, root, path, *flags).splitlines()
        lines = run(compiler, root, path, "--lines", *flags).splitlines()
        if lines != [path, *(f"{s}:{i}" for s, i in zip(plain[1:], (2, 4, 6), strict=True))]:
            raise AssertionError((compiler, flags, lines))
        [mod] = json.loads(run(compiler, root, path, "--lines", "--json", *flags))["modules"]
        if mod.pop("file") != path or [d.pop("line") for d in mod["structs"] + mod["fns"]] != [2, 4, 6]:
            raise AssertionError((compiler, flags, mod))
        if [mod] != json.loads(run(compiler, root, path, "--json", *flags))["modules"]:
            raise AssertionError((compiler, flags, mod))

    # A shared directory shortens text headers only. JSON keeps each usable path.
    helper = source.with_name("helper.qq")
    helper.write_text("pub answer() uint: 42\n")
    source.write_text('import "helper.qq"\npub iface Adder:\n add(n uint) uint\npub value() uint: helper.answer()\n')
    lines = run(compiler, root, path, "--lines").splitlines()
    if lines[:2] != ["# dir: nested", source.name] or lines[-2:] != [helper.name, "answer() uint:1"]:
        raise AssertionError((compiler, lines))
    if run(compiler, root, "./nested//./locations.qq", "--lines").splitlines() != lines:
        raise AssertionError((compiler, lines))
    for flags in ((), ("--no-deps",)):
        mods = json.loads(run(compiler, root, path, "--lines", "--json", *flags))["modules"]
        paths = [path] if flags else [path, "nested/helper.qq"]
        if [m["file"] for m in mods] != paths or mods[0]["ifaces"][0]["methods"][0]["line"] != 3:
            raise AssertionError((compiler, flags, mods))

    # Separate methods from grouped parameters and from the optional source line.
    source = root / "methods.qq"
    source.write_text("iface Reader:\n read(start, count uint) uint uses io\n stop()\n")
    expected = "iface Reader: read(start, count) uint uses io; stop()"
    for flags in ((), ("--no-deps",)):
        for suffix, opts in (("", ()), (":1", ("--lines",))):
            lines = run(compiler, root, source.name, *flags, *opts).splitlines()
            if lines != [source.name, expected + suffix]:
                raise AssertionError((compiler, flags, lines))

    def sig(name, label):
        return f"{name}<T>(f {label}, x T) uint"

    source = root / "callbacks.qq"
    source.write_text("".join(f"{sig(name, label)}: sizeof(T)\n"
                              for name, (label, _) in CASES.items()), encoding="utf-8")
    want = {name: label for name, (_, label) in CASES.items()}
    rendered = tuple(sig(name, label) for name, label in want.items())
    for flags in ((), ("--no-deps",)):
        rows = run(compiler, root, source.name, *flags).splitlines()[1:]
        if tuple(rows) != rendered:
            raise AssertionError((compiler, flags, rows, rendered))
        replay = root / "roundtrip.qq"
        replay.write_text("".join(f"{row}: sizeof(T)\n" for row in rows), encoding="utf-8")
        for path in (source, replay):
            [module] = json.loads(run(compiler, root, path.name, "--json", *flags))["modules"]
            actual = {fn["name"]: fn["params"][0]["ty"] for fn in module["fns"]}
            if actual != want:
                raise AssertionError((compiler, flags, path, actual, want))
    # Reparse the displayed declaration. A misplaced suffix can still type-check.
    source = root / "returns.qq"
    source.write_text("""plain(cb fn(uint) uint!lost) (fn(uint) uint!lost): cb
relay<T>(cb ?fn(T) T!lost) (?fn(T) T!lost)!busy: cb
factory<T>(cb Fn(T) T) (Fn(T) T) uses io: cb
""", encoding="utf-8")
    for flags in ((), ("--no-deps",)):
        rows = run(compiler, root, source.name, *flags).splitlines()[1:]
        replay.write_text("".join(f"{row}: cb\n" for row in rows), encoding="utf-8")

        def contracts(path):
            [mod] = json.loads(run(compiler, root, path.name, "--json", *flags))["modules"]
            return {fn["name"]: fn for fn in mod["fns"]}

        original, printed = contracts(source), contracts(replay)
        if len(printed) != 3 or printed != original:
            raise AssertionError((compiler, flags, rows, original, printed))

    # Generic bodies use the AST even when dependencies are checked.
    source = root / "failures.qq"
    source.write_text("""direct<T>(x T) uint!bad(uint): fail bad(trust { 1 })
guard<T>(x T,ok bool) uint!bad(uint):
 ok else fail bad(trust arena { 2 })
 3
plain<T>(x T) uint!empty: fail empty
""", encoding="utf-8")
    for flags in ((), ("--no-deps",)):
        [module] = json.loads(run(compiler, root, source.name, "--json", *flags))["modules"]
        tags = {fn["name"]: (fn.get("trust"), fn.get("arena")) for fn in module["fns"]}
        if tags != {"direct": (True, None), "guard": (True, True), "plain": (None, None)}:
            raise AssertionError((compiler, flags, module))

    print(f"{compiler.name}: {len(CASES)} callable types in both signature modes")


def check_syntax_type_json(qq, qqc, root):
    sdk = root / "type_sources"
    sdk.mkdir()
    length = 'uint[1 + ((T.kind == "closure") as uint)]'
    reflection = sdk / "reflection.qq"
    reflection.write_text(f"""/// A record with a reflected array length.
struct Reflected<T>:
 data {length}

enum Payload<T>:
 empty
 array(data {length})

measure<T>(data {length}) {length}: data
""", encoding="utf-8")
    escaped = r'byte["a\\b\"c".len]'
    text_lengths = sdk / "text_lengths.qq"
    text_lengths.write_text(f"const DATA {escaped} = [1,2,3,4,5]\nmut cell {escaped}\n",
                            encoding="utf-8")

    scalars = sdk / "scalars.qq"
    scalars.write_text("const N uint=2\nconst K=3\nmut g uint=trust { 1 }\nmut h\nmut n=1\nmut flag=true\n", encoding="utf-8")

    def check_globals(mod, parsed):
        types = [(row["name"], row["ty"]) for row in mod["globals"]]
        expected = [("g", "uint"), ("h", "uint"),
                    ("n", "<inferred>" if parsed else "uint"), ("flag", "<inferred>" if parsed else "bool")]
        if types != expected:
            raise AssertionError((types, expected))

    def check_reflection(mod, include_enum):
        [row] = mod["fns"]
        fields = [mod["structs"][0]["fields"][0]["ty"], row["params"][0]["ty"], row["ret"]]
        if include_enum:
            fields.append(mod["enums"][0]["payloads"][0]["fields"][0]["ty"])
        if any(v != length for v in fields):
            raise AssertionError((mod, length))

    def check_lengths(mod, expected):
        actual = (mod["consts"][0]["ty"], mod["globals"][0]["ty"])
        if actual != (expected, expected):
            raise AssertionError((mod, expected))

    for compiler in (qqc, qq):
        for flags in ((), ("--no-deps",), ("--no-deps", "--layout")):
            parsed = compiler == qq and flags == ("--no-deps",)
            expected = ["const N:uint=2", "const K=3" if parsed else "const K:uint=3",
                        "mut g uint", "mut h uint", "mut n" if parsed else "mut n uint",
                        "mut flag" if parsed else "mut flag bool"]
            lines = run(compiler, root, scalars, *flags).splitlines()[1:]
            if lines != expected:
                raise AssertionError((compiler, flags, lines, expected))
            [mod] = json.loads(run(compiler, root, scalars, "--json", *flags))["modules"]
            check_globals(mod, parsed)

        [mod] = json.loads(run(compiler, root, reflection, "--no-deps", "--json"))["modules"]
        check_reflection(mod, include_enum=True)
        [mod] = json.loads(run(compiler, root, text_lengths, "--no-deps", "--json"))["modules"]
        check_lengths(mod, "byte[5]" if compiler == qqc else escaped)

    for flags in ((), ("--all",)):
        proc = subprocess.run([qq, "std", "--json", *flags, "reflection", "text_lengths", "scalars"],
                              env=dict(os.environ, QQ_STD=str(sdk)), cwd=root,
                              capture_output=True, text=True, timeout=20)
        if proc.returncode != 0 or proc.stderr:
            raise AssertionError((flags, proc))
        reflected, strings, globals_mod = json.loads(proc.stdout)["modules"]
        check_globals(globals_mod, parsed=True)
        check_reflection(reflected, include_enum=bool(flags))
        check_lengths(strings, escaped)
    print("PASS quoted and escaped type expressions in signature JSON and SDK summaries")


def check_extern_json(qq, qqc, root):
    (root / "abi.qq").write_text("struct FfiCell: value u32\n", encoding="utf-8")
    source = root / "externs.qq"
    source.write_text('''import abi as renamed

extern "native.fetch$1" fetch(src const *renamed.FfiCell, n usize, mode u32) *renamed.FfiCell uses io alloc mem
extern "native_probe" probe(n uint) uint uses io req ( n < 9 ) && n > 0 ens ret < 9
extern ready()
extern "_native_visible" visible()
extern "public_link" _local(hidden) uses io
plain() uint: 7
''', encoding="utf-8")

    def params(**types):
        return [{"name": name, "ty": ty} for name, ty in types.items()]

    def expected(parsed, only_pub):
        cell = "renamed.FfiCell" if parsed else "FfiCell"
        rows = [
            dict(name="fetch", link_name="native.fetch$1", line=3, ret=f"*{cell}",
                 params=params(src=f"const *{cell}", n="usize" if parsed else "uint",
                               mode="u32" if parsed else "word"),
                 uses=["io", "alloc", "mem"] if parsed else ["mem", "alloc", "io"]),
            dict(name="probe", link_name="native_probe", line=4, params=params(n="uint"),
                 ret="uint", uses=["io"], req=["(n < 9) && (n > 0)"], ens=["ret < 9"]),
            dict(name="ready", link_name="ready", line=5),
            dict(name="visible", link_name="_native_visible", line=6),
        ]
        if parsed and not only_pub:
            rows.append(dict(name="_local", link_name="public_link", line=7,
                             params=params(hidden="uint"), uses=["io"]))
        return rows

    cases = (
        (("--no-deps",), True, False, False),
        (("--no-deps", "--pub"), True, True, False),
        ((), False, False, True),
        (("--pub",), False, True, True),
        (("--no-deps", "--layout", "--pub"), False, True, False),
    )
    probe = 'extern "native_probe" probe(n) uint uses io req (n < 9) && (n > 0) ens ret < 9:4'
    for flags, parsed, only_pub, include_abi in cases:
        lines = run(qq, root, source.name, "--lines", *flags).splitlines()
        if [line for line in lines if line.startswith('extern "native_probe" ')] != [probe]:
            raise AssertionError((flags, probe, lines))
        rows = json.loads(run(qq, root, source.name, "--json", "--lines", *flags))["modules"]
        modules = {row["name"]: row for row in rows}
        if modules.keys() != ({"externs", "abi"} if include_abi else {"externs"}):
            raise AssertionError((flags, rows))
        got, want = modules["externs"].get("externs"), expected(parsed, only_pub)
        if got != want:
            raise AssertionError((flags, want, got))
        if [row["name"] for row in modules["externs"]["fns"]] != ["plain"]:
            raise AssertionError((flags, rows))
        if include_abi and "externs" in modules["abi"]:
            raise AssertionError((flags, rows))

    def abi(rows, effects_key):
        return [(row["name"], row["link_name"], row.get("params", []), row.get("ret", "void"),
                 row.get(effects_key, [])) for row in rows]

    want = abi(expected(False, True), "uses")
    for flags in (("--pub",), ("--no-deps", "--pub")):
        rows = json.loads(run(qqc, root, source.name, "--json", *flags))["modules"]
        got = abi(next(row["externs"] for row in rows if row["name"] == "externs"), "effects")
        if got != want:
            raise AssertionError((flags, want, got))
    print(f"{qq.name}: {len(cases)} extern signature modes, {qqc.name}: two resolved ABI controls")


def check_serve_aliases(qq, root, std):
    entry = root / "main.qq"
    entry.write_text("import faults: Read\nread(cb Fn() uint!Read) uint!Read: cb()?\n", encoding="utf-8")
    alias = root / "faults.qq"
    alias.write_text("type Read=eof|bad(uint)\n", encoding="utf-8")
    with session(qq, root, entry.name, std=std) as query:
        def compare(contract):
            fresh = query("s", fresh=True)
            if fresh["out"].count(f"!{contract}") != 2 or "type Read" in fresh["out"]:
                raise AssertionError(fresh)
            live = query("s")
            if live != fresh:
                raise AssertionError((live, fresh))

        compare("bad(uint)|eof")
        checked = query("c")
        if checked.get("ok") is not True:
            raise AssertionError(checked)
        compare("bad(uint)|eof")
        original = alias.stat()
        alias.write_text("type Read=cut|err(uint)\n", encoding="utf-8")
        os.utime(alias, ns=(original.st_atime_ns, original.st_mtime_ns))
        compare("cut|err(uint)")
        alias.write_text("type Read=)\n", encoding="utf-8")
        compare("Read")
        alias.unlink()
        compare("Read")
        alias.write_text("type Read=eof|bad(uint)\n", encoding="utf-8")
        compare("bad(uint)|eof")

    # A check can load callable syntax outside the signature roots.
    entry.write_text("import faults: Read\ntype Local=eof|bad(uint)\n"
                     "read() uint!Read: 0\nlocal() uint!Local: 0\n", encoding="utf-8")
    alias.write_text("type Read=eof|bad(uint)\nwith_cb(cb Fn() uint!Read) uint!Read: cb()?\n",
                     encoding="utf-8")
    with session(qq, root, entry.name, std=std) as query:
        fresh = query("s", fresh=True)
        checked = query("c")
        live = query("s")
        if checked.get("ok") is not True or live != fresh:
            raise AssertionError((checked, live, fresh))
        if "read() uint!Read" not in live["out"] or "local() uint!Local" not in live["out"]:
            raise AssertionError(live)


def doc_signatures(qq, source, tags):
    names = [f"std/{source.stem}.{name}" for name in tags]
    proc = subprocess.run([qq, "doc", *names], env=dict(os.environ, QQ_STD=str(source.parent)),
                          cwd=source.parent, capture_output=True, text=True, timeout=20)
    if proc.returncode or proc.stderr:
        raise AssertionError(proc)
    return sorted(line.removeprefix("Signature: ") for line in proc.stdout.splitlines()
                  if line.startswith("Signature: "))


def trust_signatures(compiler, source, flags, tags, returns=None):
    [mod] = json.loads(run(compiler, source.parent, source.name, "--json", *flags))["modules"]
    if sorted(fn["name"] for fn in mod["fns"]) != sorted(tags):
        raise AssertionError((compiler, flags, mod))
    for fn in mod["fns"]:
        name = fn["name"]
        tag = tags[name]
        if (fn.get("trust") is not (True if tag else None)
                or fn.get("arena") is not (True if tag == "[trust arena]" else None)
                or (returns is not None and fn.get("ret", "") != returns[name])):
            raise AssertionError((compiler, flags, fn, tag, returns))
    return sorted(run(compiler, source.parent, source.name, *flags).splitlines()[1:])


def check_trust(qq, qqc, root):
    # Two valid operator chains together exceed the recursive walker budget.
    chain = " + 1" * 155
    source = root / "trusts.qq"
    source.write_text("""required(x uint) uint req trust { x > 0 }: x
ensured<T>(x T) T ens trust arena { true }: x
nested(x uint) uint:
 f = || trust { x }
 f()
mixed<T>(x T) T req trust { true }:
 f = || trust arena { x }
 f()
ranged(n uint) uses panic: for i..n inv trust { i <= n }: _ = i
iterated(items []uint) uses panic: for item in items inv trust arena { true }: _ = item
looped(flag bool) uses panic: while flag inv trust { true }: break
caller(x uint) uint: nested(x)
typed(x uint) uint:
 if uint.is_int: return x
 else:
  y [trust arena { 1 }]uint
  return 0
body(x uint) uint: if uint.is_int: x else: trust { 0 }
""" + f"deep<T>(x T) uint: ((trust arena {{ 1 }}){chain}){chain}\n", encoding="utf-8")
    tags = dict.fromkeys(("required", "nested", "ranged", "looped", "body"), "[trust]")
    tags.update(dict.fromkeys(("ensured", "mixed", "iterated", "deep"), "[trust arena]"))
    tags["caller"] = tags["typed"] = ""

    def check_rows(rows):
        got = []
        for row in rows:
            name = row.partition("(")[0].partition("<")[0]
            got.append((name, "".join(re.findall(r"\[trust(?: arena)?\]", row))))
        if sorted(got) != sorted(tags.items()):
            raise AssertionError((rows, got, tags))

    for flags in ((), ("--no-deps",)):
        for compiler in (qq, qqc):
            check_rows(trust_signatures(compiler, source, flags, tags))
    check_rows(doc_signatures(qq, source, tags))

    # Parse-only queries still describe defaults rejected by constant checking.
    source = root / "defaults.qq"
    source.write_text("arg(x uint=trust { 1 }) uint: x\n", encoding="utf-8")
    [mod] = json.loads(run(qq, root, source.name, "--no-deps", "--json"))["modules"]
    [arg] = mod["fns"]
    if arg.get("trust") is not True or "arena" in arg:
        raise AssertionError(arg)
    print(f"PASS trust tags on {len(tags)} declarations in signatures and symbol docs")


def check_move_trust(qq, qqc, root):
    # Checked move literals become capture records. Keep the closure's own
    # result label distinct from the trust tag on its enclosing declaration.
    source = root / "moves.qq"
    source.write_text("""outer(x uint): move |y uint| {
 f = || trust arena { y }
 x + f()
}
direct(x uint): move |y uint| { trust { x + y } }
via(x uint): direct(x)
wrapped(x uint) (OwnedFn(uint) uint) uses alloc: move |y| { trust arena { x + y } }
""", encoding="utf-8")
    tags = {"outer": "[trust arena]", "direct": "[trust]", "via": "", "wrapped": "[trust arena]"}
    inner = "<closure(y) uint [trust]>"
    returns = dict(outer="<closure(y) uint>", direct=inner, via=inner, wrapped="OwnedFn(uint) uint")
    parsed = dict(returns, outer="", direct="", via="")

    def check_rows(lines, param, results):
        expected = []
        for name, tag in tags.items():
            ret = results[name]
            if name == "wrapped":
                ret = f"({ret}) uses alloc"
            expected.append(" ".join(filter(None, (f"{name}({param})", ret, tag))))
        if lines != sorted(expected):
            raise AssertionError((lines, expected))

    for flags, results in (((), returns), (("--no-deps",), parsed)):
        check_rows(trust_signatures(qq, source, flags, tags, results), "x", results)
        # The seed resolves return types even with --no-deps.
        check_rows(trust_signatures(qqc, source, flags, tags, returns), "x", returns)
    check_rows(doc_signatures(qq, source, tags), "x uint", returns)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, required=True)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--std", type=Path, default=Path("std"))
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(args.std.resolve())
    os.environ["QQ_NO_CACHE"] = "1"
    with tempfile.TemporaryDirectory(prefix="qq_sigs_callables_") as tmp:
        root = Path(tmp)
        for compiler in (args.qqc.resolve(), args.qq.resolve()):
            verify(compiler, root)
        check_syntax_type_json(args.qq.resolve(), args.qqc.resolve(), root)
        check_extern_json(args.qq.resolve(), args.qqc.resolve(), root)
        check_serve_aliases(args.qq.resolve(), root, args.std.resolve())
        check_trust(args.qq.resolve(), args.qqc.resolve(), root)
        check_move_trust(args.qq.resolve(), args.qqc.resolve(), root)


if __name__ == "__main__":
    main()
