#!/usr/bin/env python3
"""Focused checks for symbol docs and safety origin accounting."""

from __future__ import annotations

import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from query_session import session


CONST_UNKNOWN = " [const?]"
RECEIVER_NOTES = (
    " [accepts const receiver]",
    " [const receiver requires mem]",
    " [mutable result from const receiver requires mem]",
    CONST_UNKNOWN,
)
CONST_HELP = " [const receiver? Run qq check.]"


def callable_rows(lines):
    # Named data declarations can also contain function types and enum payloads.
    data = ("struct ", "extern struct ", "enum ", "const ", "mut ", "type ", "@")
    return sorted(line for line in lines if line.startswith("  ") and "(" in line
                  and not line.lstrip().startswith(data))


def card_signatures(text: str) -> list[str]:
    rows = text.splitlines()
    notes = [line for line in rows if line.endswith((CONST_HELP, CONST_UNKNOWN))]
    if notes and (not notes[0].endswith(CONST_HELP) or text.count(CONST_HELP) != 1):
        raise AssertionError(text)
    return [strip_receiver_note(line) for line in rows]


def strip_receiver_note(line: str) -> str:
    for note in (*RECEIVER_NOTES, CONST_HELP):
        if line.endswith(note):
            return line.removesuffix(note)
    return line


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


def check_nested_overflow(qq: Path, sdk: Path) -> None:
    modules = ("std/north/common", "std/south/common")
    # A selector ending in .qq is a literal file. Longer names force an overflow.
    names = "".join(f"const extended_label_for_card_{i}={i}\n" for i in range(40))
    for i, module in enumerate(modules):
        file = sdk / (module[4:] + ".qq")
        file.parent.mkdir()
        file.write_text("const qq=7\n" + names + f"const pick={i}\niface Sink: write(id uint) bool uses io\n")
    cards = run(qq, sdk, "doc", "--compact", *modules)
    expansions = [line for line in cards.stdout.splitlines() if line.startswith("qq doc --all ")]
    if cards.returncode or cards.stderr or expansions != [f"qq doc --all {modules[0]}"]:
        raise AssertionError(cards)
    for i, (module, card) in enumerate(zip(modules, cards.stdout.rstrip().split("\n\n"), strict=True)):
        label, *lines = card.splitlines()
        if (label != module or "  const qq=7" not in lines or f"  const pick={i}" in lines
                or "  iface Sink: write(id) bool uses io" not in lines or lines[-1] != f"qq doc {module}.pick"):
            raise AssertionError(card)
        lookup = run(qq, sdk, "doc", module + ".pick")
        if lookup.returncode or lookup.stderr or lookup.stdout.strip() != f"Signature: const pick={i}":
            raise AssertionError(lookup)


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
    receiver = "\nCheck the call with qq check before using a const *Pair receiver."
    public = {
        "Pair.get": "Pair<T>.get() T" + receiver,
        "Pair.read": "Pair<T>.read() T" + receiver,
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
        if not (result.returncode == 0 and result.stdout.strip() == "Signature: " + expected):
            raise AssertionError(result)
    documented = run(qq, sdk, "doc", "std/doc_case.Pair")
    if not (documented.returncode == 0 and not documented.stderr):
        raise AssertionError(documented)
    if not (documented.stdout == (
        "Signature: struct Pair<T> {first, second T}\n"
        "Replace the type parameters in `qq doc 'std/doc_case.Pair<T>'` to check Send and Sync.\n"
        "Some fields are private to this module.\n"
        "Documentation: A public pair.\n"
        f"Methods:\n  Pair<T>.get() T{CONST_HELP}\n  Pair<T>.read() T{CONST_UNKNOWN}\n\n"
    )):
        raise AssertionError(documented)
    (sdk / "doc_case.extless").write_text("extless_marker() uint: 1\n")
    (sdk / "doc_case.dotted.qq").write_text("dotted_marker() uint: 2\n")
    files = run(qq, sdk, "doc", "std/doc_case.extless", "std/doc_case.dotted.qq")
    if not (files.returncode == 0 and not files.stderr):
        raise AssertionError(files)
    if not ("extless_marker()" in files.stdout and "dotted_marker()" in files.stdout):
        raise AssertionError(files)
    for name, marker in (("real", "first_marker"), ("other", "second_marker")):
        module = sdk / name
        module.mkdir()
        (module / "example.qq").write_text(f"{marker}() uint: 1\n")
    first = "std/real/example.first_marker"
    second = "std/other/example.second_marker"
    distinct = run(qq, sdk, "doc", first, second)
    if not (distinct.returncode == 0 and not distinct.stderr):
        raise AssertionError(distinct)
    if not (distinct.stdout == (f"{first}\nSignature: first_marker() uint\n\n"
                               f"{second}\nSignature: second_marker() uint\n\n")):
        raise AssertionError(distinct)
    try:
        (sdk / "alias").symlink_to("real", target_is_directory=True)
    except OSError:
        if os.name != "nt":
            raise
    else:
        alias = "std/alias/example.first_marker"
        for queries in ((first, alias), (alias, first)):
            batch = run(qq, sdk, "doc", *queries)
            if not (batch.returncode == 0 and not batch.stderr):
                raise AssertionError(batch)
            if not (batch.stdout == "".join(f"{q}\nSignature: first_marker() uint\n\n" for q in queries)):
                raise AssertionError(batch)
    for name in ("Internal", "_Hidden", "_Hidden.read", "_offset", "get", "test_only",
                 "Pair._secret", "Pair.internal", "Pair<T>air", "<T>Pair", "Pair<>",
                 "Pair<T><U>", "Pair<T>.g<U>et"):
        result = run(qq, sdk, "doc", "std/doc_case." + name)
        if not (result.returncode == 2 and not result.stdout and "public symbol not found" in result.stderr):
            raise AssertionError(result)


def check(qq: Path, std: Path) -> None:
    doc = run(qq, std, "doc", "std/fs.write_atomic")
    if not (doc.returncode == 0):
        raise AssertionError((doc.stdout, doc.stderr))
    if not ("Signature: write_atomic(" in doc.stdout):
        raise AssertionError()
    if not ("Effects: alloc io" in doc.stdout):
        raise AssertionError()
    if not ("Error triggers: io, open, write" in doc.stdout):
        raise AssertionError()
    if not ("Documentation: " in doc.stdout):
        raise AssertionError()
    if not (len(doc.stdout) < 2000):
        raise AssertionError()

    queries = ("std/json_builder.Obj.finish", "std/fs.write_atomic", "std/json_builder.Obj.add_str")
    singles = [run(qq, std, "doc", query) for query in queries]
    if not (all(row.returncode == 0 and not row.stderr for row in singles)):
        raise AssertionError(singles)
    batch = run(qq, std, "doc", *queries)
    if not (batch.returncode == 0 and not batch.stderr):
        raise AssertionError(batch)
    if not (batch.stdout == "".join(f"{query}\n{row.stdout}" for query, row in zip(queries, singles))):
        raise AssertionError(batch)
    bad = "std/json_builder.Obj.member_does_not_exist"
    missing = run(qq, std, "doc", queries[0], bad)
    if not (missing.returncode == 2 and missing.stdout == f"{queries[0]}\n{singles[0].stdout}"):
        raise AssertionError(missing)
    if not (f"public symbol not found: {bad}" in missing.stderr):
        raise AssertionError(missing)
    file = "std/json_builder.qq"
    page = run(qq, std, "doc", "--no-deps", file)
    if not (page.returncode == 0 and not page.stderr):
        raise AssertionError(page)
    rows = {queries[0]: f"{queries[0]}\n{singles[0].stdout}", file: page.stdout + "\n"}
    for mixed in ((queries[0], file), (file, queries[0])):
        result = run(qq, std, "doc", *mixed)
        if not (result.returncode == 0 and not result.stderr):
            raise AssertionError(result)
        if not (result.stdout == "".join(rows[query] for query in mixed)):
            raise AssertionError(result)

    note = "This card shows the generic declaration. Verify call effects with qq check.\n"
    for shown, canonical in (
        ("std/vec.new<T>", "std/vec.new"),
        ("std/vec.Vec<T>.pop", "std/vec.Vec.pop"),
        ("std/map.Map<K,V>.get", "std/map.Map.get"),
        ("std/map.Map<str,vec.Vec<uint>>.get", "std/map.Map.get"),
        ("std/map.Map<str,Vec2<uint>>.get", "std/map.Map.get"),
        ("std/map.Map<(str,uint),vec.Vec<uint>>.get", "std/map.Map.get"),
        ("std/map.Map<str,OwnedFn() uint>.get", "std/map.Map.get"),
        ("std/map.Map<str,OwnedFn() -> uint>.get", "std/map.Map.get"),
        ("std/map.Map<str,OwnedFn() -> []uint>.get", "std/map.Map.get"),
        ("std/map.Map<(str,uint,),vec.Vec<uint,>,>.get", "std/map.Map.get"),
    ):
        result = run(qq, std, "doc", shown)
        expected = run(qq, std, "doc", canonical)
        if not (result.returncode == 0 and result.stdout.count(note) == 1):
            raise AssertionError(result)
        if not (result.stdout.replace(note, "", 1) == expected.stdout):
            raise AssertionError(result)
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
        if not (result.returncode == 2 and not result.stdout and "public symbol not found" in result.stderr):
            raise AssertionError(result)

    method = run(qq, std, "doc", "std/html.Tag.attr")
    if not (method.returncode == 0):
        raise AssertionError((method.stdout, method.stderr))
    if not ("Signature: Tag.attr(" in method.stdout):
        raise AssertionError()
    if not ("Documentation: " in method.stdout):
        raise AssertionError()

    dt_doc = run(qq, std, "doc", "std/time.DateTime")
    if not (dt_doc.returncode == 0):
        raise AssertionError((dt_doc.stdout, dt_doc.stderr))
    if not ("Signature: struct DateTime {" in dt_doc.stdout):
        raise AssertionError()
    if not ("Methods:\n" in dt_doc.stdout):
        raise AssertionError()
    if not (f"  DateTime.to_unix_ns_i64() int!badtime{RECEIVER_NOTES[0]}\n" in dt_doc.stdout):
        raise AssertionError()
    if not (f"  DateTime.fmt_rfc3339(b *str.Buf) uses alloc{RECEIVER_NOTES[0]}\n" in dt_doc.stdout):
        raise AssertionError()

    modules = tuple(f"std/{path.stem}" for path in sorted(std.glob("*.qq")))

    def listing(*flags):
        result = run(qq, std, "doc", *flags, *modules)
        if result.returncode or result.stderr or "More names." in result.stdout:
            raise AssertionError((flags, result.returncode, result.stderr))
        cards = {lines[0]: lines[1:] for card in result.stdout.rstrip().split("\n\n")
                 if (lines := card.splitlines())}
        if set(cards) != set(modules):
            raise AssertionError(set(cards) ^ set(modules))
        return cards

    compact = listing("--compact")
    full = listing("--all")
    for mod, lines in compact.items():
        expanded = card_signatures("\n".join(full[mod]))
        # Preserve every callable, including its effects and overload count.
        actual = callable_rows(lines)
        expected = callable_rows(expanded)
        if actual != expected:
            raise AssertionError((mod, actual, expected))
        size = sum(len(line.encode()) + 1 for line in lines if line.startswith("  "))
        data = size - sum(len(line.encode()) + 1 for line in actual)
        if not 0 <= data <= 800:
            raise AssertionError((mod, data))
        omitted = len(expanded) - sum(line.startswith("  ") for line in lines)
        if any(line.startswith("No public symbols.") for line in lines):
            continue
        counts = [line for line in lines if line.startswith("+")]
        if omitted < 0 or counts != ([f"+{omitted} more."] if omitted else []):
            raise AssertionError((mod, omitted, counts))
    if not any(line.startswith("+") for line in compact["std/webgl_const"]):
        raise AssertionError(compact["std/webgl_const"])
    if not any(line.startswith("  Vec<T>.push(") and line.endswith(CONST_UNKNOWN)
               for line in full["std/vec"]):
        raise AssertionError(full["std/vec"])
    if not compact["std/cookies"][-1].startswith("  Reader.next("):
        raise AssertionError(compact["std/cookies"])
    for mod, required in {
        "std/fs": ("open(path str) File!open uses io", "MmapRo.len() uint", "File.read_into("),
        "std/http": ("should_keep_alive(req const *Req) bool", "Resp.body() str", "Conn.write_resp(",
                     "Req.body(", "Server.accept(", "connect_keepalive(", "serve_listen("),
        "std/time": ("now() Instant uses io", "parse_rfc3339("),
        "std/vec": ("Vec<T>.get(i uint) T", "Vec<T>.at(i uint) ?const *T", "Vec<T>.at_mut(i uint) ?*T"),
    }.items():
        for signature in required:
            if not any(row.startswith("  " + signature) for row in compact[mod]):
                raise AssertionError((mod, signature))

    doc_help = run(qq, std, "help", "doc")
    if (doc_help.returncode or "qq doc --compact" not in doc_help.stdout
            or "qq doc --all std/vec" not in doc_help.stdout or "qq api" in doc_help.stdout):
        raise AssertionError(doc_help)
    main_help = run(qq, std, "--help")
    if not (main_help.returncode == 0 and "api <mod...>" not in main_help.stdout):
        raise AssertionError(main_help)

    checked = run(qq, std, "find", "checked_")
    if not (checked.returncode == 0 and "... (+" not in checked.stdout):
        raise AssertionError(checked)
    for fn in ("checked_add_u64", "checked_sub_i64", "checked_neg_i64", "checked_div_i64", "checked_mod_i64", "checked_mul_i64"):
        if not (fn in checked.stdout):
            raise AssertionError((fn, checked.stdout))
    broad = run(qq, std, "find", "parse")
    broad_lines = broad.stdout.splitlines()
    if not (
        broad.returncode == 0
        and len(broad_lines) == 21
        and broad_lines[-1].startswith("... (+")
        and "use --all or narrow query)" in broad_lines[-1]
    ):
        raise AssertionError(broad_lines)
    broad_all = run(qq, std, "find", "--all", "parse")
    broad_all_lines = broad_all.stdout.splitlines()
    if not (
        broad_all.returncode == 0
        and len(broad_all_lines) > 20
        and not any(l.startswith("... (+") for l in broad_all_lines)
    ):
        raise AssertionError(broad_all_lines[-3:])
    broad_json = run(qq, std, "find", "--all", "parse", "--json")
    if not (broad_json.returncode == 0 and len(json.loads(broad_json.stdout)) == len(broad_all_lines)):
        raise AssertionError(broad_json)

    guide = run(qq, std, "guide", "std", "fz")
    if not (guide.returncode == 2 and "std/fs" in guide.stderr):
        raise AssertionError((guide.stdout, guide.stderr))

    for mod_file in ("std/html.qq", "std/bytes.qq"):
        file_doc = run(qq, std, "doc", mod_file)
        if not (file_doc.returncode == 0):
            raise AssertionError((mod_file, file_doc.stdout, file_doc.stderr))
        if not (file_doc.stdout.strip()):
            raise AssertionError((mod_file, file_doc.stdout, file_doc.stderr))

    with tempfile.TemporaryDirectory(prefix="qq-introspection-") as raw:
        root = Path(raw)
        check_declarations(qq, root)
        check_nested_overflow(qq, root)
        local = root / "nested dir" / "local.qq"
        local.parent.mkdir()
        args = ", ".join(f"argument_{i} uint" for i in range(70))
        long_fn = f"long_fn({args}) uint: argument_0\n"
        small_fns = "".join(f"item_{i}(input str) uint: input.len\n" for i in range(40))
        local.write_text(long_fn + small_fns, encoding="utf-8")
        local_doc = run(qq, std, "doc", "--compact", str(local))
        full_doc = run(qq, std, "doc", "--all", str(local))
        if local_doc.returncode or full_doc.returncode or local_doc.stdout != full_doc.stdout:
            raise AssertionError((local_doc, full_doc))
        if "  item_0(input str) uint\n" not in local_doc.stdout or "  long_fn(" not in local_doc.stdout:
            raise AssertionError(local_doc)
        grouped = root / "grouped.qq"
        grouped.write_text(
            "make(f OwnedFn() uint) (OwnedFn() uint, uint): (f, 0)\n"
        )
        sigs = run(qq, std, "sigs", "--no-deps", str(grouped))
        expected = "make(f OwnedFn() uint) (OwnedFn() uint, uint)"
        if sigs.returncode != 0 or expected not in sigs.stdout or " ((OwnedFn(" in sigs.stdout:
            raise AssertionError(sigs)
        source = root / "main.qq"
        source.write_text('extern "c_probe" probe() uint\nmain() uint uses mem: probe()\n')
        safety = run(qq, std, "safety", "--json", str(source))
        if not (safety.returncode == 0):
            raise AssertionError((safety.stdout, safety.stderr))
        report = json.loads(safety.stdout)
        if not (report["root_extern"] == 1):
            raise AssertionError(report)
        parts = (
            "root_unresolved_obligations",
            "std_unresolved_obligations",
            "dependency_unresolved_obligations",
        )
        if not (all(name in report for name in parts)):
            raise AssertionError(report)
        if not (report["unresolved_obligations"] == sum(report[name] for name in parts)):
            raise AssertionError()
        source.write_text("""make(a uint) (OwnedFn(uint) uint) uses alloc:
 move |x uint| { trust { a+x } }
main() int uses alloc:
 f=make(1)
 _=f(2)
 0
""")
        safety = run(qq, std, "safety", "--json", str(source))
        if not (safety.returncode == 0):
            raise AssertionError((safety.stdout, safety.stderr))
        report = json.loads(safety.stdout)
        cli_counts = (report["unsafe_blocks"], report["root_unsafe_blocks"], report["reachable_trust_count"])
        with session(qq, root, source.name, std=std) as query:
            if not (query("c")["ok"]):
                raise AssertionError()
            live = query("safety")
        live_counts = (live["unsafe_blocks"], live["root_unsafe_blocks"], live["reachable_trust_count"])
        if not (cli_counts == live_counts == (1, 1, 1)):
            raise AssertionError((report, live))


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=Path("bin/qq"))
    parser.add_argument("--std", type=Path, default=Path("std"))
    args = parser.parse_args()
    check(args.qq.resolve(), args.std.resolve())
    print("introspection checks passed")


if __name__ == "__main__":
    main()
