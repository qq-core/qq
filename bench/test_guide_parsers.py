#!/usr/bin/env python3
"""Check compact SDK guide rows for parsing and replacing text."""

import argparse
import os
from pathlib import Path
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SIGNATURES = {
    "vec": (
        "Vec.len uint",
        "Vec<T>.get(i uint) T",
        "Vec<T>.ref(i uint) const *T",
        "Vec<T>.at(i uint) ?const *T",
    ),
    "str": (
        "lines(s str) Lines",
        "Lines.next() ?str",
    ),
    "par": (
        "SharedLock<T>.lock() LockGuard<T> uses sync",
        "LockGuard<T>.as_mut() *T",
    ),
    "fs": (
        "read_all(path str) str.Buf!open|read uses io alloc",
    ),
    "yaml": (
        "parse(src str, max_depth uint = 64, max_map_entries uint = _MAX_NODES) Doc!bad_yaml uses alloc",
        "Doc.get_path(path str) ?uint",
        "Entries.next() ?(str, uint)",
    ),
    "toml": (
        "parse(src str, max_bytes uint = DEFAULT_MAX_BYTES, max_items uint = DEFAULT_MAX_ITEMS) "
        "Doc!badtoml|limit uses alloc",
        "Doc.get(sec, k str) ?str",
        "Doc.find(sec, k str) ?uint",
        "Doc.val_kind(i uint) ValKind",
        "Doc.val(i uint) str",
        "parse_str_array(raw str, out *vec.Vec<str>, pool *str.Buf)!badtoml uses alloc",
        "parse_inline_table_typed(raw str, out *vec.Vec<TypedKv>, pool *str.Buf)!badtoml uses alloc",
        "Doc.close() uses alloc",
    ),
    "xml": (
        "scanner(src str, max_depth uint = 128) Scanner",
        "Scanner.next() Tok!bad_xml",
        "Tok.raw str",
        "Tok.attr_iter() AttrIter",
        "AttrIter.next() ?Attr!bad_xml",
        "Attr.val str",
        "normalize_text(s str) Buf!bad_xml uses alloc",
        "unescape_attr(s str) Buf!bad_xml uses alloc",
    ),
    "regex": (
        "compile(pat str) Regex!badregex uses alloc",
        "Regex.find_from(s str, pos uint) ?Match uses alloc",
        "Match.start uint",
        "Match.end uint",
        "Captures.get(i uint, s str) ?str",
    ),
    "csv": (
        "reader(src str, delim byte = ',') Reader",
        "Reader.next_row(out *Row) bool!badquote uses alloc",
        "Reader.next_field(scratch *str.Buf) ?Field!badquote uses alloc",
        "Field.val str",
        "Field.end_row bool",
        "Writer.end() uses alloc",
    ),
    "mem": ("swap<T>(a, b *T)", "replace<T>(dst *T, val T) T"),
    "json": (
        "ObjIter.next() ?(str, str)",
        "unescape_str(raw_inner str, out *str.Buf)!badjson uses alloc",
    ),
    "json_builder": (
        "Obj.finish() str uses alloc",
        "Obj.into_buf() str.Buf uses alloc",
        "Arr.finish() str uses alloc",
        "Arr.into_buf() str.Buf uses alloc",
    ),
    "gzip": (
        "decompress_single(data const []byte, max_out uint) str.Buf!badgzip|bomb|crc uses alloc",
        "decompress_str(s str, max_out uint) str.Buf!badgzip|bomb|crc uses alloc",
        "verify<R>(reader *R, max_out uint) (uint, uint)!read|badgzip|bomb|crc uses io alloc",
    ),
    "gzip_enc": (
        "compress_str_level(s str, level uint) str.Buf uses alloc",
        "Encoder.write(s str, dst *str.Buf) uses alloc",
        "Encoder.finish(dst *str.Buf) uses alloc",
    ),
}

NOTES = {
    "par": ("After v=guard.as_mut(), use for i..v.len and edit v[i] directly. "
            "For nested vectors, use for j..v[i].items.len and edit v[i].items[j]."),
    "vec": ("get(i) copies a non-owning element. ref(i) borrows an element. Both trap out of bounds. "
            "at(i) returns an optional borrow. For non-owning elements, v?[i] returns an optional copy. "
            "Read v.len for the element count."),
    "xml": ("Tokens and attributes borrow the input. Use normalize_text for text and unescape_attr for attributes. "
            "Both decode predefined entities and character references. "
            "The scanner validates DOCTYPE without expanding its entities."),
    "toml": "Use an empty section for root keys. Doc.get and Doc.val borrow decoded strings or raw value text.",
    "json": ("ObjIter.next returns unquoted keys with escapes intact. Decode with unescape_str. "
             "For JSON Lines, validate each line from str.lines."),
    "json_builder": "Use finish() for a borrowed view or into_buf() for an owned buffer. Call reset() before adding more.",
    "gzip": ("Use decompress_single for exactly one member with no trailing bytes. "
             "For compression levels or incremental writes, use std/gzip_enc."),
    "gzip_enc": ("Use for compression levels or incremental writes. "
                 "For bounded decompression or verification, use std/gzip."),
    "mem": ("Use mem.swap(&s.cur, &s.next) to exchange two distinct live fields. "
            "Use old = mem.replace(&s.cur, fresh) to store the new value and keep the old one."),
}


def check(qq: Path, std: Path) -> None:
    def invoke(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(qq), "guide", *args],
            env=dict(os.environ, QQ_STD=str(std)),
            capture_output=True, text=True, timeout=20,
        )

    def guide(*modules: str) -> subprocess.CompletedProcess[str]:
        return invoke("std", *modules)

    singles = {}
    for name, signatures in SIGNATURES.items():
        p = guide(name)
        assert p.returncode == 0 and not p.stderr, p
        row, = p.stdout.splitlines()
        header, *items = row.split("  ")
        assert header == f"std/{name}" and set(signatures) <= set(items), p
        assert len(row.encode()) <= 1200, p
        singles[name] = p.stdout

    order = ("csv", "gzip_enc", "yaml", "toml", "xml", "regex", "gzip", "json", "mem")
    batch = guide(
        "std/csv.qq", "std/gzip_enc.qq", "yaml", "std/toml.qq", "csv",
        "toml.qq", "std/toml", "toml", "std/xml.qq", "std/regex", "xml", "std/yaml.qq", "gzip", "json",
        "std/mem.qq", "mem", "std/mem",
    )
    assert batch.returncode == 0 and not batch.stderr, batch
    assert batch.stdout == "".join(singles[name] for name in order), batch

    sync = guide("sync")
    assert sync.returncode == 0 and not sync.stderr and sync.stdout.startswith("std/sync  "), sync
    par = invoke("par")
    assert par.returncode == 0 and not par.stderr and par.stdout == singles["par"], par
    direct = invoke("std/par.qq", "sync", "par", "std/sync")
    assert direct.returncode == 0 and not direct.stderr, direct
    assert direct.stdout == singles["par"] + sync.stdout, direct

    for args in (("concurrency",), ("std", "concurrency"), ("par", "concurrency", "sync", "concurrency")):
        topic = invoke(*args)
        assert (topic.returncode, topic.stdout, topic.stderr) == (0, direct.stdout, ""), topic
    ordered = invoke("sync", "concurrency")
    assert (ordered.returncode, ordered.stdout, ordered.stderr) == (0, sync.stdout + par.stdout, ""), ordered
    mixed = invoke("concurrency", "tomll")
    assert mixed.returncode == 2 and mixed.stdout == direct.stdout and "Did you mean std/toml" in mixed.stderr, mixed

    all_rows = guide()
    assert all_rows.returncode == 0 and not all_rows.stderr, all_rows
    topics = subprocess.run(
        [str(qq), 'guide'], env=dict(os.environ, QQ_STD=str(std / '.missing-guide-sdk')),
        capture_output=True, text=True, timeout=20,
    )
    assert topics.returncode == 0 and not topics.stderr and len(topics.stdout) < 350, topics
    usage, heading, names, spec = topics.stdout.splitlines()
    assert usage == 'usage: qq guide [std] [mod...]' and heading == 'SDK topics for qq guide std', topics
    assert spec == 'For language syntax, see https://qq-lang.com/reference/', topics
    modules = [row.split()[0].removeprefix('std/') for row in all_rows.stdout.splitlines()]
    assert names.split() == modules + ['concurrency'], topics
    for name, note in NOTES.items():
        row, = (line for line in all_rows.stdout.splitlines() if line.startswith(f"std/{name}  "))
        assert singles[name] == f"{row}  {note}\n", all_rows

    for typo, module in (("yml", "yaml"), ("tomll", "toml"), ("regx", "regex"), ("xmll", "xml"), ("cv", "csv")):
        p = guide("yaml", typo)
        assert p.returncode == 2 and p.stdout == singles["yaml"], p
        assert f"Did you mean std/{module}" in p.stderr, p
        direct = invoke("yaml", typo)
        assert (direct.returncode, direct.stdout, direct.stderr) == (p.returncode, p.stdout, p.stderr), direct


def main() -> None:
    if not __debug__:
        raise SystemExit("Guide checks require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    check(args.qq.resolve(), args.std.resolve())
    print("parser guide rows, selection order, aliases, and suggestions passed")


if __name__ == "__main__":
    main()
