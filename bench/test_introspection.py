#!/usr/bin/env python3
"""Focused checks for symbol docs and safety origin accounting."""

from __future__ import annotations

import argparse
import json
import os
import re
import subprocess
import tempfile
from pathlib import Path

from query_session import session


def run(qq: Path, std: Path, *args: str, cwd: Path | None = None) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ, QQ_STD=str(std))
    return subprocess.run(
        [str(qq), *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        check=False,
        timeout=30,
    )


def check_declarations(qq: Path, sdk: Path) -> None:
    # Public declarations may refer to private values or sit beside private notes.
    (sdk / "doc_case.qq").write_text("""/// A public pair.
struct Pair<T>: first T, _reserved uint, second T
Pair<T>.get() T: first
Pair<T>.read() T: first
Pair<T>._secret() uint: _reserved
pkg Pair<T>.internal() uint: _reserved
read() uint: 1
enum State: Ready, Busy
iface Readable: get() uint
type Trouble = short | bad
mut counter uint = 0
extern "value_u" value() uint uses io
pkg struct Internal: n uint
struct _Hidden: n uint
_Hidden.read() uint: n
/// Private notes.
const _offset = 3; const OFFSET = _offset + 2
test "test_only": assert(OFFSET==5)
""")
    public = {
        "Pair.get": "Pair<T>.get() T",
        "Pair.read": "Pair<T>.read() T",
        "read": "read() uint",
        "State": "enum State: Ready Busy\nThread safety: Send, Sync",
        "Readable": "iface Readable: get() uint",
        "Trouble": "type Trouble=short|bad",
        "counter": "mut counter uint",
        "value": 'extern "value_u" value() uint uses io',
        "OFFSET": "const OFFSET=5",
    }
    for name, expected in public.items():
        result = run(qq, sdk, "doc", "std/doc_case." + name)
        assert result.returncode == 0 and result.stdout.strip() == "Signature: " + expected, result
    documented = run(qq, sdk, "doc", "std/doc_case.Pair")
    assert documented.returncode == 0 and not documented.stderr, documented
    assert documented.stdout == (
        "Signature: struct Pair<T> {first, second T}\n"
        "Some fields are private to this module.\n"
        "Documentation: A public pair.\n"
        "Methods:\n  Pair<T>.get() T\n  Pair<T>.read() T\n\n"
    ), documented
    method = run(qq, sdk, "doc", "std/doc_case.Pair.get")
    assert method.stdout == "Signature: Pair<T>.get() T\n\n", method
    (sdk / "doc_case.extless").write_text("extless_marker() uint: 1\n")
    (sdk / "doc_case.dotted.qq").write_text("dotted_marker() uint: 2\n")
    files = run(qq, sdk, "doc", "std/doc_case.extless", "std/doc_case.dotted.qq")
    assert files.returncode == 0 and not files.stderr, files
    assert "extless_marker()" in files.stdout and "dotted_marker()" in files.stdout, files
    for name, marker in (("real", "first_marker"), ("other", "second_marker")):
        module = sdk / name
        module.mkdir()
        (module / "example.qq").write_text(f"{marker}() uint: 1\n")
    first = "std/real/example.first_marker"
    second = "std/other/example.second_marker"
    distinct = run(qq, sdk, "doc", first, second)
    assert distinct.returncode == 0 and not distinct.stderr, distinct
    assert distinct.stdout == (f"{first}\nSignature: first_marker() uint\n\n"
                               f"{second}\nSignature: second_marker() uint\n\n"), distinct
    try:
        (sdk / "alias").symlink_to("real", target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
    else:
        alias = "std/alias/example.first_marker"
        for queries in ((first, alias), (alias, first)):
            batch = run(qq, sdk, "doc", *queries)
            assert batch.returncode == 0 and not batch.stderr, batch
            assert batch.stdout == "".join(f"{q}\nSignature: first_marker() uint\n\n" for q in queries), batch
    for name in ("Internal", "_Hidden", "_Hidden.read", "_offset", "get", "test_only",
                 "Pair._secret", "Pair.internal", "Pair<T>air", "<T>Pair", "Pair<>",
                 "Pair<T><U>", "Pair<T>.g<U>et"):
        result = run(qq, sdk, "doc", "std/doc_case." + name)
        assert result.returncode == 2 and not result.stdout and "public symbol not found" in result.stderr, result


def check(qq: Path, std: Path) -> None:
    doc = run(qq, std, "doc", "std/fs.write_atomic")
    assert doc.returncode == 0, (doc.stdout, doc.stderr)
    assert "Signature: write_atomic(" in doc.stdout
    assert "Effects: alloc io" in doc.stdout
    assert "Error triggers: io, open, write" in doc.stdout
    assert "Documentation: " in doc.stdout
    assert len(doc.stdout) < 2000

    queries = ("std/json_builder.Obj.finish", "std/fs.write_atomic", "std/json_builder.Obj.add_str")
    singles = [run(qq, std, "doc", query) for query in queries]
    assert all(row.returncode == 0 and not row.stderr for row in singles), singles
    batch = run(qq, std, "doc", *queries)
    assert batch.returncode == 0 and not batch.stderr, batch
    assert batch.stdout == "".join(f"{query}\n{row.stdout}" for query, row in zip(queries, singles)), batch
    bad = "std/json_builder.Obj.member_does_not_exist"
    missing = run(qq, std, "doc", queries[0], bad)
    assert missing.returncode == 2 and missing.stdout == f"{queries[0]}\n{singles[0].stdout}", missing
    assert f"public symbol not found: {bad}" in missing.stderr, missing
    file = "std/json_builder.qq"
    page = run(qq, std, "doc", "--no-deps", file)
    assert page.returncode == 0 and not page.stderr, page
    rows = {queries[0]: f"{queries[0]}\n{singles[0].stdout}", file: page.stdout + "\n"}
    for mixed in ((queries[0], file), (file, queries[0])):
        result = run(qq, std, "doc", *mixed)
        assert result.returncode == 0 and not result.stderr, result
        assert result.stdout == "".join(rows[query] for query in mixed), result

    note = "This card shows the generic declaration. Verify call effects with qq check.\n"
    for shown, canonical in (
        ("std/vec.new<T>", "std/vec.new"),
        ("std/vec.Vec<T>.pop", "std/vec.Vec.pop"),
        ("std/map.Map<K,V>.get", "std/map.Map.get"),
        ("std/map.Map<str,vec.Vec<uint>>.get", "std/map.Map.get"),
        ("std/map.Map<str,Vec2<uint>>.get", "std/map.Map.get"),
        ("std/map.Map<(str,uint),vec.Vec<uint>>.get", "std/map.Map.get"),
        ("std/vec.Vec<[]uint>.pop", "std/vec.Vec.pop"),
        ("std/map.Map<str,OwnedFn() uint>.get", "std/map.Map.get"),
        ("std/map.Map<str,OwnedFn() -> uint>.get", "std/map.Map.get"),
        ("std/map.Map<str,OwnedFn() -> []uint>.get", "std/map.Map.get"),
        ("std/map.Map<(str,uint,),vec.Vec<uint,>,>.get", "std/map.Map.get"),
    ):
        result = run(qq, std, "doc", shown)
        expected = run(qq, std, "doc", canonical)
        assert result.returncode == 0 and result.stdout.count(note) == 1, result
        assert result.stdout.replace(note, "", 1) == expected.stdout, result
    for name in ("std/vec.new<T", "std/vec.Vec<T>>.pop", "std/vec.Vec<T><U>.pop",
                 "std/vec.Vec<T>air.pop", "std/vec.<T>Vec.pop", "std/vec.Vec<>.pop",
                 "std/vec.Vec<T>.p<U>op", "std/map.Map<str,vec.Vec<>>.get",
                 "std/map.Map<str,vec.Vec<uint><bool>>.get",
                 "std/map.Map<str,vec.Vec<uint>tail>.get",
                 "std/vec.Vec<<uint>>.pop", "std/map.Map<str,<uint>>.get",
                 "std/map.Map<str,vec.<uint>>.get", "std/map.Map<,str>.get",
                 "std/map.Map<str,,vec.Vec<uint>>.get",
                 "std/map.Map<(str,vec.Vec<uint,,>),uint>.get",
                 "std/map.Map<(str,map.Map<str,,uint>),uint>.get",
                 "std/map.Map<(str,,uint),uint>.get", "std/map.Map<str,7<uint>>.get",
                 "std/map.Map<str,OwnedFn() ->>.get",
                 "std/map.Map<(str,uint>.get", "std/map.Map<str,uint[4>.get",
                 "std/map.Map<([str)],uint>.get"):
        result = run(qq, std, "doc", name)
        assert result.returncode == 2 and not result.stdout and "public symbol not found" in result.stderr, result

    method = run(qq, std, "doc", "std/html.Tag.attr")
    assert method.returncode == 0, (method.stdout, method.stderr)
    assert "Signature: Tag.attr(" in method.stdout
    assert "Documentation: " in method.stdout

    dt_doc = run(qq, std, "doc", "std/time.DateTime")
    assert dt_doc.returncode == 0, (dt_doc.stdout, dt_doc.stderr)
    assert "Signature: struct DateTime {" in dt_doc.stdout
    assert "Methods:\n" in dt_doc.stdout
    assert "  DateTime.to_unix_ns_i64() int!badtime\n" in dt_doc.stdout
    assert "  DateTime.fmt_rfc3339(b *str.Buf) uses alloc\n" in dt_doc.stdout

    modules = ("std/fs", "std/http", "std/cookies", "std/time", "std/vec")
    compact = run(qq, std, "doc", "--compact", *modules)
    assert compact.returncode == 0, (compact.stdout, compact.stderr)
    cards = {lines[0]: lines[1:] for card in compact.stdout.strip().split("\n\n")
             if (lines := card.splitlines())}
    assert set(cards) == set(modules), compact.stdout
    required = {
        "std/fs": (("open(path str) File!open uses io", "MmapRo.len() uint"),
                   {"File", "read_all", "write_all", "write_atomic", "File.read_into"}),
        "std/http": (("should_keep_alive(req const *Req) bool", "Resp.body() str"),
                     {"Req", "Server", "Conn", "connect_keepalive", "get_url", "serve_listen",
                      "Conn.write_resp", "Req.body", "Server.accept"}),
        "std/time": (("now() Instant uses io",), {"parse_rfc3339"}),
        "std/vec": (("Vec<T>.get(i uint) T", "Vec<T>.at(i uint) ?const *T", "Vec<T>.at_mut(i uint) ?*T"),
                    {"Vec", "VecIntoIter", "Vec.push", "VecIntoIter.next"}),
    }
    for mod, (signatures, needed) in required.items():
        *rows, tail = cards[mod]
        previews = [row for row in rows if "(" in row]
        names = []
        for row in rows:
            if row in previews:
                continue
            group, sep, rest = row.strip().partition(": ")
            if sep:
                names.extend(f"{group}.{name}" for name in rest.split())
            else:
                names.extend(group.split())
        assert all("  " + signature in previews for signature in signatures), cards[mod]
        preview_names = {re.sub(r"<[^<>]*>", "", signature.strip().split("(")[0]) for signature in previews}
        assert needed <= preview_names | set(names), cards[mod]
        assert len(names) == len(set(names)) and not preview_names & set(names), cards[mod]
        full = run(qq, std, "doc", "--compact", "--all", mod)
        assert full.returncode == 0 and "qq doc --compact --all" not in full.stdout, full
        assert set(previews) <= set(full.stdout.splitlines()), (previews, full)
        omitted = len(full.stdout.splitlines()) - 1 - len(previews) - len(names)
        summary = f"+{omitted} more. " if omitted else ""
        if tail != f"{summary}qq doc {mod}.<symbol> or qq doc --compact --all {mod}":
            raise AssertionError((tail, full))
    assert cards["std/cookies"][-1].startswith("  Reader.next("), cards["std/cookies"]

    module_args = tuple(f"std/{path.stem}" for path in sorted(std.glob("*.qq")))
    compact_std = run(qq, std, "doc", "--compact", *module_args)
    assert compact_std.returncode == 0, (compact_std.stdout[-2000:], compact_std.stderr)
    std_cards = {card.splitlines()[0]: card for card in compact_std.stdout.strip().split("\n\n") if card}
    assert len(std_cards) == len(module_args), (len(std_cards), len(module_args))
    assert max(len(card.encode()) for card in std_cards.values()) <= 1620
    _, names, more = std_cards["std/webgl_const"].splitlines()
    full = run(qq, std, "doc", "--compact", "--all", "std/webgl_const")
    omitted = len(full.stdout.splitlines()) - 1 - len(names.split())
    assert full.returncode == 0 and omitted > 0, full
    expected = f"+{omitted} more. qq doc std/webgl_const.<symbol> or qq doc --compact --all std/webgl_const"
    if more != expected:
        raise AssertionError(more)

    removed_api = run(qq, std, "api", "std/time")
    assert removed_api.returncode == 2 and not removed_api.stdout and "unknown command 'api'" in removed_api.stderr, removed_api
    api_help = run(qq, std, "help", "api")
    assert api_help.returncode == 2 and "unknown command 'api'" in api_help.stderr, api_help
    doc_help = run(qq, std, "help", "doc")
    assert doc_help.returncode == 0 and "qq doc --compact" in doc_help.stdout and "qq api" not in doc_help.stdout, doc_help
    main_help = run(qq, std, "--help")
    assert main_help.returncode == 0 and "api <mod...>" not in main_help.stdout, main_help

    checked = run(qq, std, "find", "checked_")
    assert checked.returncode == 0 and "... (+" not in checked.stdout, checked
    for fn in ("checked_add_u64", "checked_sub_i64", "checked_neg_i64", "checked_div_i64", "checked_mod_i64", "checked_mul_i64"):
        assert fn in checked.stdout, (fn, checked.stdout)
    broad = run(qq, std, "find", "parse")
    broad_lines = broad.stdout.splitlines()
    assert broad.returncode == 0 and len(broad_lines) == 21 and broad_lines[-1].startswith("... (+") and "use --all or narrow query)" in broad_lines[-1], broad_lines
    broad_all = run(qq, std, "find", "--all", "parse")
    broad_all_lines = broad_all.stdout.splitlines()
    assert broad_all.returncode == 0 and len(broad_all_lines) > 20 and not any(l.startswith("... (+") for l in broad_all_lines), broad_all_lines[-3:]
    broad_json = run(qq, std, "find", "--all", "parse", "--json")
    assert broad_json.returncode == 0 and len(json.loads(broad_json.stdout)) == len(broad_all_lines), broad_json

    guide = run(qq, std, "guide", "std", "fz")
    assert guide.returncode == 2 and "std/fs" in guide.stderr, (guide.stdout, guide.stderr)

    for mod_file in ("std/html.qq", "std/bytes.qq"):
        file_doc = run(qq, std, "doc", mod_file)
        assert file_doc.returncode == 0, (mod_file, file_doc.stdout, file_doc.stderr)
        assert file_doc.stdout.strip(), (mod_file, file_doc.stdout, file_doc.stderr)

    with tempfile.TemporaryDirectory(prefix="qq-introspection-") as raw:
        root = Path(raw)
        check_declarations(qq, root)
        local = root / "nested dir" / "local.qq"
        local.parent.mkdir()
        args = ", ".join(f"argument_{i} uint" for i in range(70))
        long_fn = f"long_fn({args}) uint: argument_0\n"
        small_fns = "".join(f"item_{i}(input str) uint: input.len\n" for i in range(40))
        local.write_text(long_fn + small_fns, encoding="utf-8")
        local_doc = run(qq, std, "doc", "--compact", str(local))
        assert local_doc.returncode == 0 and "qq doc --compact --all <file>" in local_doc.stdout, local_doc
        assert "\n  item_0(input str) uint\n" in local_doc.stdout, local_doc
        assert "long_fn(" not in local_doc.stdout and " long_fn " in local_doc.stdout, local_doc
        grouped = root / "grouped.qq"
        grouped.write_text(
            'extern "c_make" make() (OwnedFn() uint, uint)\n'
        )
        sigs = run(qq, std, "sigs", "--no-deps", str(grouped))
        assert sigs.returncode == 0, (sigs.stdout, sigs.stderr)
        assert "make() (OwnedFn() uint, uint)" in sigs.stdout
        assert "make() ((OwnedFn()" not in sigs.stdout
        source = root / "main.qq"
        source.write_text('extern "c_probe" probe() uint\nmain() uint uses mem: probe()\n')
        safety = run(qq, std, "safety", "--json", str(source))
        assert safety.returncode == 0, (safety.stdout, safety.stderr)
        report = json.loads(safety.stdout)
        assert report["root_extern"] == 1, report
        parts = (
            "root_unresolved_obligations",
            "std_unresolved_obligations",
            "dependency_unresolved_obligations",
        )
        assert all(name in report for name in parts), report
        assert report["unresolved_obligations"] == sum(report[name] for name in parts)
        source.write_text("""make(a uint) (OwnedFn(uint) uint) uses alloc:
 move |x uint| { trust { a+x } }
main() int uses alloc:
 f=make(1)
 _=f(2)
 0
""")
        safety = run(qq, std, "safety", "--json", str(source))
        assert safety.returncode == 0, (safety.stdout, safety.stderr)
        report = json.loads(safety.stdout)
        cli_counts = (report["unsafe_blocks"], report["root_unsafe_blocks"], report["reachable_trust_count"])
        with session(qq, root, source.name, std=std) as query:
            assert query("c")["ok"]
            live = query("safety")
        live_counts = (live["unsafe_blocks"], live["root_unsafe_blocks"], live["reachable_trust_count"])
        assert cli_counts == live_counts == (1, 1, 1), (report, live)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=Path("bin/qq"))
    parser.add_argument("--std", type=Path, default=Path("std"))
    args = parser.parse_args()
    check(args.qq.resolve(), args.std.resolve())
    print("introspection checks passed")


if __name__ == "__main__":
    main()
