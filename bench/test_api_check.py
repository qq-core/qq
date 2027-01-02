#!/usr/bin/env python3
"""Check reproducible public API snapshots and ownership-only changes."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from seed_fixture import ROOT, seed_copy

STORE_CASES = (
    (
        "pick",
        "pick(primary, alternate str) str: primary\n",
        "pick(primary, alternate str) str: alternate\n",
        ("parameters", [["return_borrow"], []], [[], ["return_borrow"]]),
    ),
    (
        "save",
        "struct Texts: left,right str\nstruct Boxed: texts Texts\n\n"
        "save(out *Boxed,src const *Texts):\n out.texts.right=src.left\n",
        "struct Texts: left,right str\nstruct Boxed: texts Texts\n\n"
        "save(out *Boxed,src const *Texts):\n out.texts.right=src.right\n",
        (
            "relations",
            [["store", [1, ["texts", "right"]], [2, ["left"]], "value", "unproven", False]],
            [["store", [1, ["texts", "right"]], [2, ["right"]], "value", "unproven", False]],
        ),
    ),
    (
        "publish",
        'import std/str\n\npublish(out *str,pool *str.Buf) uses alloc:\n pool.push("x")\n *out=pool.as_str()\n',
        'import std/str\n\npublish(out *str,pool *str.Buf) uses alloc:\n'
        ' pool.push("x")\n *out=pool.as_str()\n _=pool.len\n',
        (
            "relations",
            [["store", [1, []], [2, None], "value", "last_write", False]],
            [["store", [1, []], [2, None], "value", "unproven", False]],
        ),
    ),
    (
        "replace",
        "replace(out *str,value str):\n *out=value\n",
        "replace(out *str,value str):\n *out=value\n _=value.len\n",
        (
            "relations",
            [["store", [1, []], [2, []], "value", "unproven", True]],
            [["store", [1, []], [2, []], "value", "unproven", False]],
        ),
    ),
)


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def records(snapshot):
    version, *rows = json.loads(snapshot)
    require(version == "qq-api-1", version)
    result = {(module, kind, name): value for module, kind, name, value in rows}
    require(len(result) == len(rows), rows)
    return result


def ownership_only(run, work):
    provider = work / "provider.qq"
    baseline = work / "api.json"
    for symbol, old, new, (fact, old_fact, new_fact) in STORE_CASES:
        provider.write_text(old, encoding="utf-8")
        original = run("api-check", "--snapshot", provider.name).stdout
        baseline.write_bytes(original)
        old_rows = records(original)
        provider.write_text(new, encoding="utf-8")
        new_rows = records(run("api-check", "--snapshot", provider.name).stdout)
        key = provider.name, "ownership", symbol
        require(old_rows.pop(key)[fact] == old_fact, (symbol, original))
        require(new_rows.pop(key)[fact] == new_fact and old_rows == new_rows, (symbol, old_rows, new_rows))
        diff = run("api-check", "--baseline", baseline.name, provider.name, status=1)
        require(diff.stdout == f'changed "provider.qq" ownership "{symbol}"\n'.encode(), diff)


def hidden_fields(run, work):
    source = work / "hidden.qq"
    baseline = work / "hidden.json"
    base = "struct Item: key uint, _extra uint\nstruct Shelf<T>: key T, _extra uint\n"

    def snap(body):
        source.write_text(body, encoding="utf-8")
        return run("api-check", "--snapshot", source.name).stdout

    # A private marker can remove Sync alone or both capabilities without changing ownership.
    public = ("struct _Inner<T>: id T, _mark MARK\nstruct Item: _v _Inner<uint>\n"
              "enum Event: Empty, Value(_Inner<uint>)\nstruct Shelf<T>: _v _Inner<T>\n"
              "enum Response<T>: Empty, Value(_Inner<T>)\n")
    baseline.write_bytes(snap(public.replace("MARK", "uint")))
    for ty in ("cell.NoSync", "os.ThreadBound", "?*uint"):
        imports = f"import std/{ty.split('.')[0]}\n" if "." in ty else ""
        rows = records(snap(imports + public.replace("MARK", ty)))
        diff = run("api-check", "--baseline", baseline.name, source.name, status=1)
        changed = []
        for kind, name in (("enums", "Event"), ("enums", "Response"), ("structs", "Item"), ("structs", "Shelf")):
            row = rows[source.name, kind, name]
            require(row.get("not_sync") and bool(row.get("not_send")) == (ty != "cell.NoSync"), row)
            changed.append(f'changed "hidden.qq" {kind} "{name}"')
        require(diff.stdout.decode().splitlines() == changed, diff)

    original = snap(base)
    baseline.write_bytes(original)
    for ty in ("u32", "?uint"):
        require(snap(base.replace("_extra uint", f"_renamed {ty}")) == original, ty)

    for ty in ("T", "T[2]"):
        row = records(snap(f"struct Shelf<T>: key T, _extra {ty}\n"))[source.name, "structs", "Shelf"]
        require(row["init_from"] == row["move_from"] == row["cleanup_from"] == ["T"], row)

    nested = "_Pair<" * 10 + "T" + ">" * 10
    pairs = snap(f"struct _Pair<T>: a T, b T\nstruct Shelf<T>: _extra {nested}\n")
    row = records(pairs)[source.name, "structs", "Shelf"]
    require(row["init_from"] == row["move_from"] == row["cleanup_from"] == ["T"], row)

    wrapper = "import std/mem\nstruct Shelf<T>: key uint, _extra mem.Uninit<T>\n"
    row = records(snap(wrapper))[source.name, "structs", "Shelf"]
    require(row["move_from"] == ["T"] and "init_from" not in row and "cleanup_from" not in row, row)

    row = records(snap(wrapper.replace("key uint", "key T")))[source.name, "structs", "Shelf"]
    require(row["init_from"] == row["move_from"] == row["cleanup_from"] == ["T"], row)

    sdk = snap("import std/cell\nimport std/mem\n"
               "struct CellBox<T>: key T, _val cell.Cell<byte>\n"
               "struct Storage<T>: key T, _val mem.Uninit<Vec<byte>>\n")
    for name in ("CellBox", "Storage"):
        row = records(sdk)[source.name, "structs", name]
        require(row["move_only"] and "cleanup" not in row and "requires_init" not in row, row)

    for ty, facts in (("*uint", {"requires_init": True}),
                      ("?Vec<byte>", {"move_only": True, "cleanup": ["alloc"]}),
                      ("_Inner", {"move_only": True, "cleanup": ["io"]})):
        helper = "struct _Inner: id uint\n_Inner.close() uses io: _=0\n" if ty == "_Inner" else ""
        changed = snap(helper + base.replace("_extra uint", f"_extra {ty}"))
        require(b"_extra" not in changed and b"_Inner" not in changed, changed)
        rows = records(changed)
        for name in ("Item", "Shelf"):
            row = rows[source.name, "structs", name]
            require(facts.items() <= row.items(), row)
        diff = run("api-check", "--baseline", baseline.name, source.name, status=1)
        require(diff.stdout == b'changed "hidden.qq" structs "Item"\nchanged "hidden.qq" structs "Shelf"\n', diff)

    # A container drops its live elements even when no caller has specialized close yet.
    storage = """import std/mem
struct _Res: id uint
_Res.close() uses io: _=0
struct _Entry<T>: value T, children Vec<_Entry<T>>
struct Holder: _v Vec<_Res>
struct Shelf<T>: _v Vec<T>
struct Nested<T>: _v ?Vec<_Entry<Vec<T>>>
struct Raw<T>: _v Vec<mem.Uninit<T>>
struct Manual: _v Vec<_Res>
Manual.close() uses state: _=0
struct Custom<T>: _v Vec<T>
Custom<T>.close() uses state: _=0
struct Wrapped<T>: _v Custom<T>
@zero_valid struct _Zero<T>: value T
struct Slots<T>: _v _Zero<T>
"""
    rows = records(snap(storage))
    require(rows[source.name, "structs", "Holder"]["cleanup"] == ["alloc", "io"], rows)
    for name in ("Shelf", "Nested"):
        row = rows[source.name, "structs", name]
        require(row["cleanup"] == ["alloc"] and row["cleanup_from"] == ["T"] and "init_from" not in row, row)
    for name in ("Raw", "Manual", "Custom", "Wrapped"):
        row = rows[source.name, "structs", name]
        require(row["cleanup"] == ["alloc" if name == "Raw" else "state"] and "cleanup_from" not in row, row)
    require(rows[source.name, "structs", "Slots"]["init_from"] == ["T"], rows)


def cleanup_contracts(run, work):
    source = work / "holder.qq"

    def snapshot(body):
        source.write_text(body, encoding="utf-8")
        return records(run("api-check", "--snapshot", source.name).stdout)

    heads = "struct Box<T>: item _Slot<T>\nenum Entry<T>: First(_Slot<T>), Empty\n"
    for bound in ("0", "1 - 1", "_count", "1 + 0", "1", "T.size"):
        rows = snapshot(f"_count=0\nstruct _Slot<T>: data T[{bound}]\n" + heads)
        for kind, name in (("structs", "Box"), ("enums", "Entry")):
            row = rows[source.name, kind, name]
            for key in ("init_from", "move_from", "cleanup_from"):
                require(row.get(key, []) == ([] if bound in ("0", "1 - 1", "_count") else ["T"]), (bound, row))

    for close in ("(): _=id", "<U>(): _=U.size", "()!bad: fail bad", "() uint: id"):
        rows = snapshot("struct Root: id uint\nstruct _Slot<T>: id uint\nstruct Nested: item Root\n" + heads
                        + f"pkg Root.close{close}\npkg _Slot<T>.close{close}\n")
        for kind, name in (("structs", "Root"), ("structs", "Nested"), ("structs", "Box"), ("enums", "Entry")):
            row = rows[source.name, kind, name]
            require(row["move_only"] and row.get("invalid_cleanup", False) == (close != "(): _=id"), (close, row))


def public_obligations(run, work):
    source = work / "public.qq"
    imported = work / "other.qq"
    baseline = work / "public.json"
    base = """import other
struct Root: key uint
struct Shelf<T>: key T
enum Message: Empty, Scalar(uint)
enum Response<T>: Empty, Value(T)
struct _Inner: id uint
struct Local: item _Inner
struct External<T>: item other.Host, rest T
struct Private<T>: _item other.Host, rest T
enum Later: Empty, Value(_Inner)
enum First<T>: Value(_Inner), Other(T)
"""
    methods = """pkg Root.close() uses state: other.touch()
pkg Shelf<T>.close() uses state: other.touch()
pkg Message.close() uses state: other.touch()
pkg Response<T>.close() uses state: other.touch()
_Inner.close() uses io: _=0
"""
    imported.write_text("struct Host: id uint\n", encoding="utf-8")
    source.write_text(base, encoding="utf-8")
    original = run("api-check", "--snapshot", source.name).stdout
    baseline.write_bytes(original)

    def signature():
        modules = json.loads(run("sigs", "--pub", "--json", source.name).stdout)["modules"]
        return next(module for module in modules if module["name"] == "public")

    sigs = signature()
    source.write_text(base.replace("_item ", "_new ") + "pkg Root.inspect() uint: key\n", encoding="utf-8")
    require(run("api-check", "--snapshot", source.name).stdout == original, original)

    imported.write_text("struct Host: id *uint\ntouch() uses state: _=0\nHost.close() uses io: _=0\n", encoding="utf-8")
    source.write_text(base.replace("id uint", "id *uint") + methods, encoding="utf-8")
    require(signature() == sigs, sigs)
    diff = run("api-check", "--baseline", baseline.name, source.name, status=1)
    rows = records(run("api-check", "--snapshot", source.name).stdout)
    changed = []
    for kind, names in (("enums", ("First", "Later", "Message", "Response")),
                        ("structs", ("External", "Local", "Private", "Root", "Shelf"))):
        for name in names:
            changed.append(f'changed "public.qq" {kind} "{name}"')
            row = rows[source.name, kind, name]
            owner = name in ("Root", "Shelf", "Message", "Response")
            require(row["move_only"] and row["cleanup"] == ["state" if owner else "io"], row)
            require(("requires_init" in row) == (not owner and name != "Later"), row)
            expected = ["T"] if name in ("First", "External", "Private") else []
            require(row.get("cleanup_from", []) == expected, row)
    require(diff.stdout.decode().splitlines() == changed, diff)

    sdk = records(run("api-check", "--snapshot", "std/vec", "std/cell").stdout)
    vector = sdk["std/vec.qq", "structs", "Vec"]
    require("requires_init" not in vector and vector["cleanup_from"] == ["T"], vector)
    require(vector.get("send_from") == vector.get("sync_from") == ["T"], vector)
    for name in ("Cell", "SyncCell"):
        row = sdk["std/cell.qq", "structs", name]
        require(row["move_only"] and row["init_from"] == row["cleanup_from"] == ["T"], row)
        require(row.get("send_from") == ["T"] and "sync_from" not in row, row)
        require(("not_sync" in row) == (name == "Cell"), row)


def template_types(run, work):
    for package in ("one", "two"):
        path = work / package
        path.mkdir()
        (path / "data.qq").write_text("struct Info: id uint\ntype Fault=missing(Info)\n", encoding="utf-8")
    source = work / "types.qq"
    base = """import one/data as local
struct Holder<T>: id T, info local.Info
enum Result<T>: Item(T), Error(local.Info)
Holder<T>.read(x local.Info) local.Info: x
pick<T>(x T, callback fn(T) local.Info!local.Fault) uint!absent(local.Info): 0
"""

    def snap(body):
        source.write_text(body, encoding="utf-8")
        return run("api-check", "--snapshot", source.name).stdout

    original = snap(base)
    require(snap(base.replace("local", "renamed")) == original, original)
    rows = records(original)
    pick = rows[source.name, "fns", "pick"]
    require(pick["err_payloads"] == {"absent": "one/data.qq.Info"}, pick)
    require("missing(one/data.qq.Info)" in pick["params"][1]["ty"], pick)
    other = records(snap(base.replace("one/data", "two/data")))
    changed = {(kind, name) for (_, kind, name), row in rows.items() if row != other[source.name, kind, name]}
    require(changed == {("structs", "Holder"), ("enums", "Result"), ("fns", "pick"), ("fns", "Holder.read")}, changed)


def public_imports(run, work):
    leaf = work / "leaf.qq"
    middle = work / "middle.qq"
    front = work / "front.qq"
    baseline = work / "exports.json"
    original = """pick(a,b str, count uint) str: a
struct Box: id uint
Box.size() uint: id
other() uint: 2
"""
    leaf.write_text(original, encoding="utf-8")
    middle.write_text("pub import leaf: pick, Box\n", encoding="utf-8")
    front.write_text("pub import middle: pick, Box\n", encoding="utf-8")
    roots = front.name, middle.name
    first = run("api-check", "--snapshot", *roots).stdout
    baseline.write_bytes(first)
    rows = records(first)
    for root in roots:
        require(rows[root, "reexports", "Box"] == leaf.name, rows)
        require(rows[root, "structs", "Box"]["fields"] == [{"name": "id", "ty": "uint"}], rows)
        require(rows[root, "fns", "Box.size"]["ret"] == "uint" and (root, "ownership", "Box.size") in rows, rows)
        require(rows[root, "ownership", "pick"]["parameters"] == [["return_borrow"], [], []], rows)
    front.write_text("pub import middle: pick, Box\npub import leaf: pick\n", encoding="utf-8")
    leaf.write_text(original.replace("other()", "other(x uint)"), encoding="utf-8")
    require(run("api-check", "--snapshot", *reversed(roots)).stdout == first, rows)
    wide = ", ".join(f"_hidden{i} _Wrap<byte>" for i in range(520))
    leaf.write_text(original + f"struct _Wrap<T>: item T\nstruct Unrelated<T>: {wide}\n", encoding="utf-8")
    require(run("api-check", "--snapshot", *roots).stdout == first, "unselected template")
    leaf.write_text(original.replace("count uint", "count u32"), encoding="utf-8")
    diff = run("api-check", "--baseline", baseline.name, *roots, status=1)
    require(diff.stdout.decode().splitlines() == [f'changed "{root}" fns "pick"' for root in roots], diff)
    leaf.write_text(original.replace("str: a", "str: b").replace("id uint", "id u32")
                    .replace("size() uint", "size() u32"), encoding="utf-8")
    diff = run("api-check", "--baseline", baseline.name, *roots, status=1)
    expected = [f'changed "{root}" {kind} "{symbol}"' for root in roots
                for kind, symbol in (("fns", "Box.size"), ("ownership", "pick"), ("structs", "Box"))]
    require(diff.stdout.decode().splitlines() == expected, diff)


def external_path(run, work):
    source = work / "entry.qq"
    manifest = work / "qq.toml"

    def snapshot(package, checkout):
        directory = work.parent / checkout
        directory.mkdir()
        (directory / "qq.toml").write_text(f'name="{package}"\nversion="1.0.0"\n', encoding="utf-8")
        (directory / "lib.qq").write_text("struct Item: value uint\n", encoding="utf-8")
        manifest.write_text(f'name="app"\n[deps]\n{package}={{path="../{checkout}"}}\n', encoding="utf-8")
        source.write_text(f"import {package} as d\nentry(x d.Item) uint: x.value\n", encoding="utf-8")
        (work / "qq.lock").unlink(missing_ok=True)
        run("sync", "--json")
        return run("api-check", "--snapshot", source.name).stdout

    first = snapshot("dep", "left")
    require(first == snapshot("dep", "right") and first != snapshot("other", "mirror"), first)
    require(records(first)[source.name, "fns", "entry"]["params"][0]["ty"] == "@dep/lib.qq.Item", first)
    (work / "qq.lock").unlink()


def declarations(run, work):
    hidden_fields(run, work)
    public_obligations(run, work)
    cleanup_contracts(run, work)
    template_types(run, work)
    public_imports(run, work)
    external_path(run, work)
    for folder in ("left", "right"):
        (work / folder).mkdir()
        (work / folder / "item.qq").write_text("struct Widget: id uint\n", encoding="utf-8")
    imports = "import left/item as first\nimport right/item as second\n"
    provider = work / "provider.qq"
    source = f"{imports}\nentry(w first.Widget) uint: w.id\n"
    (work / "qq.toml").write_text('name = "provider"\nentry = "provider.qq"\n', encoding="utf-8")
    provider.write_text(source, encoding="utf-8")
    baseline = work / "api.json"
    original = run("api-check", "--snapshot").stdout
    baseline.write_bytes(original)
    row = records(original)[("provider.qq", "fns", "entry")]
    require(row["params"][0]["ty"] == "left/item.qq.Widget", row)
    old_sigs = run("sigs", "--pub", "--json", provider.name).stdout

    private_edit = "\n_helper() uint: 7\n\n/// New docs.\n"
    provider.write_text(source.replace("\n\n", f"\n{private_edit}").replace("first", "renamed"), encoding="utf-8")
    require(run("api-check", "--snapshot", provider).stdout == original, original)
    require(run("api-check", "--baseline", baseline.name, "./provider.qq").stdout, baseline)
    require(run("api-check", "--snapshot", "provider.qq", "right/item.qq").stdout ==
            run("api-check", "--snapshot", "right/item.qq", "provider.qq").stdout, "root order")

    provider.write_text(source.replace("w first.", "w second."), encoding="utf-8")
    require(run("sigs", "--pub", "--json", provider.name).stdout == old_sigs, old_sigs)
    diff = run("api-check", "--baseline", baseline.name, status=1)
    require(diff.stdout == b'changed "provider.qq" fns "entry"\n', diff)

    provider.write_text("replacement() uint: 0\n", encoding="utf-8")
    diff = run("api-check", "--baseline", baseline.name, status=1)
    require(b'removed "provider.qq" fns "entry"\n' in diff.stdout, diff)
    require(b'added "provider.qq" fns "replacement"\n' in diff.stdout, diff)

    provider.write_text("entry() uint: missing\n", encoding="utf-8")
    failed = run("api-check", "--snapshot", status=1)
    require(not failed.stdout and b"error[E" in failed.stderr, failed)


def checked_types(run, work):
    provider = work / "provider.qq"
    baseline = work / "api.json"
    source = """import left/item as x

enum Envelope: Empty, Item(x.Widget), Pair(one x.Widget, two uint)
const TABLE u32[3] = [7,8,9]
const VALUE u32 = 17
const _HIDDEN u32 = 11

make(seed uint): move |delta uint| { seed+delta }
wrap(seed uint): move |delta x.Widget| { x.Widget{id=seed+delta.id} }
"""
    provider.write_text(source, encoding="utf-8")
    original = run("api-check", "--snapshot", provider.name).stdout
    baseline.write_bytes(original)
    rows = records(original)
    values = {name: value for (_, kind, name), value in rows.items() if kind == "consts"}
    require(values == {"TABLE": {"name": "TABLE", "ty": "word[3]"},
                       "VALUE": {"name": "VALUE", "ty": "word", "val": "17"}}, values)
    widget = "left/item.qq.Widget"
    payloads = rows[(provider.name, "enums", "Envelope")]["payloads"]
    require(payloads == [
        {"name": "Item", "fields": [{"name": "_0", "ty": widget}]},
        {"name": "Pair", "fields": [{"name": "one", "ty": widget}, {"name": "two", "ty": "uint"}]},
    ], payloads)
    make = rows[(provider.name, "fns", "make")]["ret"]
    wrap = rows[(provider.name, "fns", "wrap")]["ret"]
    require(make == "<closure(delta) uint>" and wrap == f"<closure(delta {widget}) {widget}>", (make, wrap))
    ordinary = json.loads(run("sigs", "--pub", "--json", provider.name).stdout)["modules"][0]
    require(ordinary["enums"][0]["payloads"][0]["fields"][0]["ty"] == "x.Widget", ordinary)
    returns = {row["name"]: row["ret"] for row in ordinary["fns"]}
    require(returns["wrap"] == "<closure(delta Widget) Widget>", ordinary)

    renamed = source.replace("as x", "as renamed").replace("x.Widget", "renamed.Widget")
    provider.write_text(renamed.replace("make(", "_private() uint: 1\nmake("), encoding="utf-8")
    require(run("api-check", "--snapshot", provider.name).stdout == original, original)
    provider.write_text(source.replace("left/item", "right/item"), encoding="utf-8")
    diff = run("api-check", "--baseline", baseline.name, provider.name, status=1)
    require(diff.stdout == (b'changed "provider.qq" enums "Envelope"\n'
                            b'changed "provider.qq" fns "wrap"\n'), diff)


def snapshot_input(run, work):
    for args in (("--baseline", "--help"), ("--baseline", "--", "--help"), ("--", "--help")):
        result = run("api-check", *args, status=2)
        require(not result.stdout and b"usage: qq api-check" in result.stderr, result)
    sdk = run("api-check", "--snapshot", "std/str").stdout
    require(("std/str.qq", "module", "") in records(sdk), sdk[:100])
    require(run("api-check", "--snapshot", "std/str.qq").stdout == sdk, "SDK shorthand")
    (work / "-h").write_bytes(sdk)
    match = run("api-check", "--baseline", "-h", "--", "std/str")
    require(match.stdout == b"Public API snapshot matches.\n", match)
    baseline = work / "invalid.json"
    _, row, *_ = json.loads(sdk)
    for invalid in ('["unknown"]', json.dumps(["qq-api-1", row, row]), '["qq-api-1",["bad"]]', '["qq-api-1",]'):
        baseline.write_text(invalid, encoding="utf-8")
        result = run("api-check", "--baseline", baseline.name, "std/str", status=2)
        require(not result.stdout and b"invalid baseline" in result.stderr, result)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, help="pair the seed with --qq and compare results")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    qq, std = args.qq.resolve(), args.std.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-api-check-") as tmp:
        work = Path(tmp).resolve() / "app"
        work.mkdir()
        seed = seed_copy(work, args.qqc.resolve(), forward_to=qq) if args.qqc else None
        settings = dict(os.environ, HOME=str(work), USERPROFILE=str(work), QQ_STD=str(std),
                        QQ_CACHE=str(work / "cache"), QQ_NO_CACHE="1")

        def invoke(exe, *args):
            return subprocess.run([exe, *args], cwd=work, env=settings, capture_output=True, timeout=120)

        def run(*args, status=0):
            result = invoke(qq, *args)
            require(result.returncode == status and (status != 0 or not result.stderr), result)
            if seed and args[0] in ("api-check", "help"):
                other = invoke(seed, *args)
                require((other.returncode, other.stdout, other.stderr) == (status, result.stdout, result.stderr), other)
            return result

        ownership_only(run, work)
        declarations(run, work)
        checked_types(run, work)
        snapshot_input(run, work)
        topic = run("help", "api-check").stdout
        require(b"qq api-check --snapshot" in topic and run("api-check", "--help").stdout == topic, "help topic")
        require(run("api-check", "--baseline", "-h", "--help").stdout == topic, "help after baseline")
    print("Public API snapshots, checked borrow changes and imported type identities passed")


if __name__ == "__main__":
    main()
