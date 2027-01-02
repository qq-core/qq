#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check SDK re-exports in single, batch, and live search."""

import argparse
import json
from pathlib import Path
import tempfile

from query_session import same, session
from seed_fixture import seed_copy
from test_introspection import run


LEAF = """type Fault = missing | rejected
/// Looks up an archived request. Restore a stored ticket.
read(id uint) uint!Fault uses io:
 if id==0: fail missing
 id
struct Ticket<T>:
 /// Payload of the ticket.
 value T
 pkg package_key uint
 _internal uint
Ticket<T>.get() T: value
Ticket<T>.label() str: "leaf"
Ticket<T>._private() T: value
pkg internal() uint: 1
spare() uint: 2
"""
EXPORTS = "Fault, read, Ticket"
FACADE = f"""import std/_leaf: spare
pub import std/_left: {EXPORTS}
pub import std/_right: {EXPORTS}
Ticket<T>.label() str: "facade"
"""


def write_sdk(sdk):
    (sdk / "island").mkdir(parents=True)
    (sdk / "_leaf.qq").write_text(LEAF, encoding="utf-8")
    (sdk / "local.qq").write_text(
        "struct Window:\n /// Visible window rows.\n height uint\n"
        "struct _Concealed: hidden uint\npkg struct Restricted: hidden uint\n"
        f'/// {"é" * 80} shared "bell"\t{"猫" * 80}\n'
        "chime() uint: 4\n",
        encoding="utf-8",
    )
    for item in ("left", "right"):
        (sdk / f"_{item}.qq").write_text(f"pub import std/_leaf: {EXPORTS}\n", encoding="utf-8")
    (sdk / "facade.qq").write_text(FACADE, encoding="utf-8")
    (sdk / "invalid.qq").write_text(
        "pub import std/_leaf: internal, _private, absent\n", encoding="utf-8"
    )
    (sdk / "cycle.qq").write_text("pub import std/_cycle: empty\n", encoding="utf-8")
    (sdk / "_cycle.qq").write_text("pub import std/cycle: empty\n", encoding="utf-8")
    (sdk / "_conflict.qq").write_text(
        "pub import std/_left: read\npub import std/_other: read\n", encoding="utf-8"
    )
    (sdk / "_other.qq").write_text("read() bool: true\n", encoding="utf-8")
    (sdk / "clash.qq").write_text("pub import std/_conflict: read\n", encoding="utf-8")
    (sdk / "routing.qq").write_text("pub import std/island/_router: fetch\n", encoding="utf-8")
    (sdk / "island/_router.qq").write_text("pub import _details: fetch\n", encoding="utf-8")
    (sdk / "_details.qq").write_text("fetch() uint: 3\n", encoding="utf-8")
    (sdk / "shadow.qq").write_text("pub import std/_details: fetch\nfetch() bool: false\n", encoding="utf-8")


def checked(exe, sdk, *args):
    p = run(exe, sdk, *args)
    if p.returncode != 0 or p.stderr:
        raise AssertionError((args, p))
    return p.stdout


def find(exe, sdk, *queries):
    return json.loads(checked(exe, sdk, "find", "--json", "--all", *queries))


def check(qq, qqc, root):
    sdk = root / "std"
    write_sdk(sdk)
    seed = seed_copy(root, qqc, forward_to=qq)
    queries = (
        "std/facade.read()", "facade.Ticket.get()", "facade.Fault",
        "std/facade.Ticket.value", "Window.height",
    )
    expected = (
        ("facade", "read", 2), ("facade", "Ticket.get", 2), ("facade", "Fault", 2),
        ("facade", "Ticket.value", 2), ("local", "Window.height", 3),
    )
    reference = checked(qq, sdk, "doc", "std/facade.read")
    assert "Error triggers: missing, rejected" in reference, reference

    for exe in (qq, seed):
        rows = {}
        for location, query in zip(expected, queries, strict=True):
            hits = find(exe, sdk, query)
            assert len(hits) == 1, (query, hits)
            hit = hits[0]
            assert (hit["mod"], hit["name"], hit["line"]) == location, hit
            rows[query] = [hit]
        assert rows[queries[0]][0]["errs"] == ["missing", "rejected"], rows
        assert rows[queries[3]][0]["sig"] == "Ticket<T>.value T", rows
        assert rows[queries[4]][0]["sig"] == "Window.height uint", rows
        excerpts = (
            ("ticket payload", queries[3], "Payload of the ticket."),
            ("visible window rows", queries[4], "Visible window rows."),
            ("stored ticket", queries[0], "Restore a stored ticket."),
        )
        for term, spelling, excerpt in excerpts:
            expected_hit = [dict(rows[spelling][0], context=excerpt)]
            result = find(exe, sdk, term)
            if "context" in rows[spelling][0] or result != expected_hit:
                raise AssertionError((spelling, term, result, rows[spelling]))
        bell, = find(exe, sdk, "bell")
        snippet = bell["context"]
        if not (snippet.startswith("... ") and ' shared "bell"\t' in snippet
                and snippet.endswith(" ...") and len(snippet.encode()) <= 120):
            raise AssertionError(snippet)
        terminal = checked(exe, sdk, "find", "bell")
        if len(terminal.splitlines()) != 1 or "\t" in terminal or r'"bell"\t' not in terminal:
            raise AssertionError(terminal)
        batch = find(exe, sdk, "bell,stored ticket")
        if batch != [{"query": term, "hits": find(exe, sdk, term)} for term in ("bell", "stored ticket")]:
            raise AssertionError(batch)
        assert find(exe, sdk, ",".join(queries)) == [
            {"query": q, "hits": rows[q]} for q in queries
        ]
        text = checked(exe, sdk, "find", "stored ticket")
        if len(text.splitlines()) != 1 or not (
            text.startswith("std/facade.qq:2 read(") and text.endswith("  Restore a stored ticket.\n")
        ):
            raise AssertionError(text)
        assert [h["mod"] for h in find(exe, sdk, "read()")] == ["facade"]
        for query in (
            "spare()", "internal()", "absent", "empty", "facade.Ticket._private", "clash.read()",
            "Ticket.value()", "Window.height()", "Ticket.package_key", "Ticket._internal",
            "_Concealed.hidden", "Restricted.hidden",
        ):
            assert not find(exe, sdk, query), query
        local, = find(exe, sdk, "shadow.fetch()")
        if (local["line"], local["sig"]) != (2, "fetch() bool"):
            raise AssertionError(local)
        label, = find(exe, sdk, "facade.Ticket.label()")
        assert label["line"] == 4, label

    with session(qq, root, std=sdk) as query:
        for q in queries:
            assert same(query, "find " + q)["out"] == rows[q]
        term = "stored ticket"
        before = same(query, "find " + term)["out"]
        if before != find(qq, sdk, term):
            raise AssertionError(before)
        path = sdk / "_leaf.qq"
        updated = LEAF.replace("rejected", "timeoutx").replace("<T>", "<U>")
        updated = updated.replace("value T", "value U").replace(" T:", " U:").replace("Restore", "Recover")
        assert len(LEAF) == len(updated)
        path.write_text(updated, encoding="utf-8")
        changed, = same(query, "find " + term)["out"]
        if changed["context"] != "Recover a stored ticket.":
            raise AssertionError(changed)
        read = same(query, "find facade.read()")["out"][0]
        assert read["errs"] == ["missing", "timeoutx"], read
        field, = same(query, "find " + queries[3])["out"]
        assert field["sig"] == "Ticket<U>.value U", field
        path.unlink()
        assert same(query, "find facade.read()")["out"] == []
        assert same(query, "find " + queries[3])["out"] == []
        path.write_text(LEAF, encoding="utf-8")
        assert same(query, "find " + queries[0])["out"] == rows[queries[0]]

        def routing():
            row, = same(query, "find routing.fetch()")["out"]
            assert row["line"] == 1, row
            return row["sig"]

        assert routing() == "fetch() uint"
        nested = sdk / "island/_details.qq"
        nested.write_text("fetch() bool: true\n", encoding="utf-8")
        assert routing() == "fetch() bool"
        nested.unlink()
        assert routing() == "fetch() uint"


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("qq", "qqc"):
        parser.add_argument(f"--{flag}", type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-find-reexports-") as tmp:
        check(args.qq, args.qqc, Path(tmp))
    print("SDK re-export discovery checks passed")
