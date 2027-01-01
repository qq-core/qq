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
    return {(module, kind, name): value for module, kind, name, value in rows}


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


def declarations(run, work):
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
        work = Path(tmp).resolve()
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
