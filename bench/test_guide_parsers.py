#!/usr/bin/env python3
"""Check compact SDK guide rows for parsing and replacing text."""

import argparse
import json
import os
from pathlib import Path
import shlex
import subprocess

ROOT = Path(__file__).resolve().parents[1]
SIGNATURES = {
    "vec": (
        "Vec.len uint",
        "Vec<T>.get(i uint) T",
        "Vec<T>.ref(i uint) const *T",
        "Vec<T>.at(i uint) ?const *T",
        "Vec<T>.set(i uint, val T)",
        "Vec<T>.replace(i uint, val T) T",
        "Vec<T>.sort()",
    ),
    "sort": (
        "slice_u64(s []uint)",
        "sort_by<T>(s []T, cmp fn(T, T) int)",
        "sort_by_ref<T>(s []T, cmp Fn(const *T, const *T) int uses io net) uses ..cmp",
        "bsearch<T>(s const []T, key T) ?uint",
    ),
    "http": (
        "req_reader(c http.Conn, max_body uint, read_timeout_ms int = net.DEFAULT_IO_TIMEOUT_MS, "
        "raw_query bool = false, max_head uint = 65536) ReqReader!limit|net uses alloc io net",
        "ReqReader.try_read(head_on_limit ?*bool = none) http.Req!badhttp|eof|limit|net|timeout|wouldblock "
        "uses alloc io net",
        "ReqReader.events() uint",
        "ReqReader.deadline() ?uint",
        "ReqReader.conn() *http.Conn",
    ),
    "owned_set": (
        "new() OwnedStrSet",
        "with_cap(cap uint) OwnedStrSet uses alloc",
        "OwnedStrSet.len() uint",
        "OwnedStrSet.has(key str) bool",
        "OwnedStrSet.add(key str) bool uses alloc",
        "OwnedStrSet.remove(key str) bool",
        "OwnedStrSet.iter() Iter",
        "Iter.next() ?str",
    ),
    "str": (
        "is_utf8(s str) bool",
        "lines(s str) Lines",
        "Lines.next() ?str",
    ),
    "par": (
        "SharedLock<T>.lock() LockGuard<T> uses sync",
        "LockGuard<T>.as_mut() *T",
    ),
    "signal": (
        "install() bool uses io sync",
        "take() int uses io sync",
    ),
    "net": (
        "Poller.wait(timeout_ms int) uint!net uses alloc net io",
        "Poller.interrupted() bool",
        "poller_with_waker() (Poller, PollWaker)!net uses alloc io net sync",
        "PollWaker.clone() PollWaker uses sync",
        "PollWaker.wake() bool uses io sync",
        "Poller.woken() bool",
    ),
    "fs": (
        "read_all(path str) str.Buf!open|read uses io alloc",
    ),
    "cli": (
        'args(valued str = "") Args uses io alloc',
        'parse(argv const []str, start uint, valued str = "") Args uses alloc',
        'Args.validate_strict(known str, valued str = "", repeatable str = "") ?Issue uses alloc',
        'Issue.message(usage str = "") str.Buf uses alloc',
        "Args.get(name str) ?str",
        "Args.values(name str) Values",
        "Args.pos_at(i uint) str req i < pos.len",
        "Args.rest vec.Vec<str>",
    ),
    "yaml": (
        "parse(src str, max_depth uint = 64, max_map_entries uint = 16384) Doc!bad_yaml uses alloc",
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
        "Scanner.next() Tok!bad_xml uses alloc",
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
    "json_pull": (
        "pull(s str) Pull",
        "Pull.enter_object() bool",
        "Pull.next_key() ?str",
        "Pull.enter_array() bool",
        "Pull.next_element() bool",
        "Pull.parse_u64() ?uint",
        "Pull.parse_i64() ?int",
        "Pull.parse_str(out *str.Buf) bool uses alloc",
        "Pull.skip_val() bool",
        "Pull.finish() bool",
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
    "cli": ('cli.args("o,tag") reads -o file and --tag=value. Args.get returns the last supplied value. '
            "Iterate Args.values for repeats. Arguments after -- go to Args.rest."),
    "par": ("After v=guard.as_mut(), use for i..v.len and edit v[i] directly. "
            "For nested vectors, use for j..v[i].items.len and edit v[i].items[j]."),
    "vec": ("get(i) copies a non-owning element. ref(i) borrows an element. Both trap out of bounds. "
            "at(i) returns an optional borrow. For non-owning elements, v?[i] returns an optional copy. "
            "set(i, x) drops the previous element. replace(i, x) returns it. Both require i < v.len. "
            "Read v.len for the element count."),
    "sort": ("For owning elements, use sort_by_ref. Return a negative value for a before b, "
             "zero for a tie and a positive value for a after b."),
    "xml": ("Tokens and attributes borrow the input. Use normalize_text for text and unescape_attr for attributes. "
            "Both decode predefined entities and character references. "
            "The scanner validates DOCTYPE without expanding its entities."),
    "toml": "Use an empty section for root keys. Doc.get and Doc.val borrow decoded strings or raw value text.",
    "net": ("In a POSIX executable, if signal.install() succeeds, p.wait(-1)? waits without a timer. "
            "Stop if p.interrupted() is true, even when sockets are ready. "
            "Use p,w=net.poller_with_waker()? and keep p on its thread. "
            "Send w.clone() to a worker. Publish state before wake(). "
            "Check p.woken() even with ready sockets. Wakes can coalesce and take no ready slots. "
            "For HTTP, pass an empty p to read_req_wakeable. "
            "Set the stop flag before w.wake(). Check it between requests. Buffered input skips the wait."),
    "signal": ("In a POSIX executable, check that signal.install() succeeds before p.wait(-1)? on a net.Poller. "
               "Stop on p.interrupted() even when sockets are ready. "
               "signal.take() clears the pending signal number. The poller stays interrupted. "
               "The interpreter accepts installation but reports no OS signals. "
               "Windows console events cannot wake a poller."),
    "json": ("ObjIter.next returns unquoted keys with escapes intact. Decode with unescape_str. "
             "For JSON Lines, use std/json_pull to read each line from str.lines in one pass."),
    "json_pull": ("Read or skip each value and check finish() after the root. "
                  "Both integer readers reject leading zeros and a plus sign. Use parse_i64 for a minus sign."),
    "json_builder": "Use finish() for a borrowed view or into_buf() for an owned buffer. Call reset() before adding more.",
    "gzip": ("Use decompress_single for exactly one member with no trailing bytes. "
             "For compression levels or incremental writes, use std/gzip_enc."),
    "gzip_enc": ("Use for compression levels or incremental writes. "
                 "For bounded decompression or verification, use std/gzip."),
    "http": ("On wouldblock wait for events() or deadline(). "
             "Idle c.read_req_wakeable(&p,n) returns canceled on w.wake(). See qq guide std net."),
    "mem": ("Use mem.swap(&s.cur, &s.next) to exchange two distinct live fields. "
            "Use old = mem.replace(&s.cur, fresh) to store the new value and keep the old one."),
}


def require(condition: bool, detail: object) -> None:
    if not condition:
        raise AssertionError(detail)


def check(qq: Path, std: Path) -> None:
    def run(*args: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [str(qq), *args],
            env=dict(os.environ, QQ_STD=str(std)),
            capture_output=True, text=True, timeout=20,
        )

    def invoke(*args: str) -> subprocess.CompletedProcess[str]:
        return run("guide", *args)

    def guide(*modules: str) -> subprocess.CompletedProcess[str]:
        return invoke("std", *modules)

    singles = {}
    for name, signatures in SIGNATURES.items():
        p = guide(name)
        require(p.returncode == 0 and not p.stderr, p)
        row, = p.stdout.splitlines()
        header, *items = row.split("  ")
        require(header == f"std/{name}" and set(signatures) <= set(items), p)
        require(len(row.encode()) <= 1200, p)
        singles[name] = p.stdout

    order = ("csv", "gzip_enc", "yaml", "toml", "xml", "regex", "gzip", "json", "mem", "cli")
    batch = guide(
        "std/csv.qq", "std/gzip_enc.qq", "yaml", "std/toml.qq", "csv",
        "toml.qq", "std/toml", "toml", "std/xml.qq", "std/regex", "xml", "std/yaml.qq", "gzip", "json",
        "std/mem.qq", "mem", "std/mem", "std/cli.qq", "cli",
    )
    require(batch.returncode == 0 and not batch.stderr, batch)
    require(batch.stdout == "".join(singles[name] for name in order), batch)

    owned_map = guide("owned_map")
    require(
        owned_map.returncode == 0 and not owned_map.stderr and owned_map.stdout.startswith("std/owned_map  "),
        owned_map,
    )
    set_aliases = invoke("std/owned_map.qq", "std/owned_set", "owned_set.qq", "owned_map", "std/owned_set.qq")
    require((set_aliases.returncode, set_aliases.stdout, set_aliases.stderr) ==
            (0, owned_map.stdout + singles["owned_set"], ""), set_aliases)
    mixed = guide("owned_set", "owned_setx")
    require(mixed.returncode == 2 and mixed.stdout == singles["owned_set"] and
            "Did you mean std/owned_set" in mixed.stderr, mixed)

    sync = guide("sync")
    require(sync.returncode == 0 and not sync.stderr and sync.stdout.startswith("std/sync  "), sync)
    par = invoke("par")
    require(par.returncode == 0 and not par.stderr and par.stdout == singles["par"], par)
    direct = invoke("std/par.qq", "sync", "par", "std/sync")
    require(direct.returncode == 0 and not direct.stderr, direct)
    require(direct.stdout == singles["par"] + sync.stdout, direct)

    for args in (("concurrency",), ("std", "concurrency"), ("par", "concurrency", "sync", "concurrency")):
        topic = invoke(*args)
        require((topic.returncode, topic.stdout, topic.stderr) == (0, direct.stdout, ""), topic)
    ordered = invoke("sync", "concurrency")
    require((ordered.returncode, ordered.stdout, ordered.stderr) == (0, sync.stdout + par.stdout, ""), ordered)
    mixed = invoke("concurrency", "tomll")
    require(mixed.returncode == 2 and mixed.stdout == direct.stdout and "Did you mean std/toml" in mixed.stderr, mixed)

    all_rows = guide()
    require(all_rows.returncode == 0 and not all_rows.stderr, all_rows)
    topics = subprocess.run(
        [str(qq), 'guide'], env=dict(os.environ, QQ_STD=str(std / '.missing-guide-sdk')),
        capture_output=True, text=True, timeout=20,
    )
    require(topics.returncode == 0 and not topics.stderr and len(topics.stdout) < 350, topics)
    usage, heading, names, spec = topics.stdout.splitlines()
    require(usage == 'usage: qq guide [std] [mod...]' and heading == 'SDK topics for qq guide std', topics)
    require(spec == 'For language syntax, see https://qq-lang.com/reference/', topics)
    modules = [row.split()[0].removeprefix('std/') for row in all_rows.stdout.splitlines()]
    require(names.split() == modules + ['concurrency'], topics)
    for name, note in NOTES.items():
        row, = (line for line in all_rows.stdout.splitlines() if line.startswith(f"std/{name}  "))
        require(singles[name] == f"{row}  {note}\n", all_rows)

    for typo, module in (("yml", "yaml"), ("tomll", "toml"), ("regx", "regex"), ("xmll", "xml"), ("cv", "csv")):
        p = guide("yaml", typo)
        require(p.returncode == 2 and p.stdout == singles["yaml"], p)
        require(f"Did you mean std/{module}" in p.stderr, p)
        direct = invoke("yaml", typo)
        require((direct.returncode, direct.stdout, direct.stderr) == (p.returncode, p.stdout, p.stderr), direct)

    for module, topic in (("fs_ops", "fs"), ("fs_walk", "fs"), ("http_host", "http")):
        miss = guide("std/" + module + ".qq")
        require(miss.returncode == 2 and not miss.stdout, miss)
        require(miss.stderr.endswith(f"Use qq doc --compact std/{module}. See also qq guide std {topic}.\n"), miss)
        related = guide(topic)
        require(related.returncode == 0 and related.stdout.startswith(f"std/{topic}  "), related)

    def suggested_find(query: str) -> list[str]:
        hint = guide(query)
        require(hint.returncode == 2 and not hint.stdout, hint)
        commands = hint.stderr.split("`")[1:-1:2]
        require(len(commands) == 1, hint)
        command = shlex.split(commands[0])
        require(command == ["qq", "find", query], hint)
        return command[1:]

    search = suggested_find("streaming compression")
    suggested_find("streaming" + " " * 64 + "compression")
    suggested_find("parse_rfc3339 timestamp")
    result = run(*search, "--json")
    require(result.returncode == 0 and not result.stderr, result)
    hits = json.loads(result.stdout)
    selector = next((f"std/{hit['mod']}.{hit['name']}" for hit in hits
                     if (hit["mod"], hit["name"]) == ("gzip_enc", "encoder")), "")
    require(bool(selector), hits)
    card = run("doc", selector)
    require(card.returncode == 0 and not card.stderr, card)
    require("Signature: encoder(level uint = 6) Encoder" in card.stdout.splitlines(), card)

    for arg in ("", "  ", 'read "line"', "read $line", "read\tline", "read, line",
                "std/streaming compression", "streaming compression.qq"):
        miss = guide(arg)
        expected = (f"qq guide std: no selection for '{arg}'. "
                    "Use qq doc --compact <mod> for an SDK module summary.\n")
        require((miss.returncode, miss.stdout, miss.stderr) == (2, "", expected), miss)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    check(args.qq.resolve(), args.std.resolve())
    print("parser guide rows, selection order, aliases, and suggestions passed")


if __name__ == "__main__":
    main()
