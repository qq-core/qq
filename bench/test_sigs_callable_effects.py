#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep effects on the correct callable when printing generic signatures."""

import argparse
import json
import os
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
    for flags, parsed, only_pub, include_abi in cases:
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


if __name__ == "__main__":
    main()
