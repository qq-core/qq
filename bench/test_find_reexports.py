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


def signature_values(qq, seed, root):
    sdk = root / "values"
    sdk.mkdir()
    source = sdk / "_bounds.qq"
    (sdk / "api.qq").write_text(
        "import std/_bounds as h\n"
        "const PUBLIC=7\nconst _TOP uint=h.SIZE-1\n"
        "pkg const LOWER int=-2\n"
        "slice(n uint=h.SIZE,k uint=PUBLIC) uint req n<=_TOP: n+k\n"
        "start(n int=LOWER) int: n\n"
        "shadow(_TOP uint) uint req _TOP>0: _TOP\n",
        encoding="utf-8",
    )
    (sdk / "_reader.qq").write_text(
        "import std/_bounds: SIZE\ntake(n uint=SIZE) uint: n\n", encoding="utf-8"
    )
    (sdk / "alias.qq").write_text("pub import std/_reader: take\n", encoding="utf-8")

    def write(n):
        source.write_text(f"pkg const SIZE uint={n}\n", encoding="utf-8")

    def signatures(n):
        return [f"slice(n = {n}, k = PUBLIC) uint req n <= {n - 1}", f"take(n = {n}) uint"]

    queries = ["api.slice()", "alias.take()"]
    write(18)
    for exe in (qq, seed):
        text = checked(exe, sdk, "std", "api", "alias")
        expected = [signatures(18)[0], "start(n int = -2) int", "shadow(_TOP) uint req _TOP > 0"]
        if any(sig not in text for sig in expected):
            raise AssertionError((expected, text))
        data = json.loads(checked(exe, sdk, "std", "--json", "api", "alias"))["modules"]
        if [m["name"] for m in data] != ["api", "alias"]:
            raise AssertionError(data)
        row = data[0]["fns"][0]
        if [p["default"] for p in row["params"]] != ["18", "PUBLIC"] or row["req"] != ["n <= 17"]:
            raise AssertionError(row)
        raw = checked(exe, sdk, "std", "--all", "api")
        if "h.SIZE" not in raw:
            raise AssertionError(raw)
        batch = find(exe, sdk, ",".join(queries))
        if [item["hits"][0]["sig"] for item in batch] != signatures(18):
            raise AssertionError(batch)

    with session(qq, root, std=sdk) as query:
        def current():
            return [same(query, "find " + q)["out"][0]["sig"] for q in queries]

        for value in (18, 27, None, 39):
            if value is None:
                source.unlink()
                direct, alias = current()
                if "h.SIZE" not in direct or "SIZE" not in alias:
                    raise AssertionError((direct, alias))
                continue
            write(value)
            got = current()
            if got != signatures(value):
                raise AssertionError((got, value))

    (sdk / "errors.qq").write_text(
        "const _N=4\ntype _Fault=empty(byte[_N])\n"
        "read(_N uint) uint!_Fault: _N\n"
        "fetch(cb fn() uint!short(byte[_N])) uint!missing(byte[_N]): 2\n",
        encoding="utf-8",
    )
    funcs = json.loads(checked(qq, sdk, "std", "--json", "errors"))["modules"][0]["fns"]
    if [f["err_payloads"] for f in funcs] != [{"empty": "byte[4]"}, {"missing": "byte[4]"}]:
        raise AssertionError(funcs)
    fetch = find(qq, sdk, "errors.fetch()")[0]
    if fetch["sig"].count("byte[4]") != 2:
        raise AssertionError(fetch)

    nested = sdk / "island" / "data"
    nested.mkdir(parents=True)
    boundary = nested.parent / "qq.toml"
    (nested / "_limit.qq").write_text("pkg const MAX uint=31\n", encoding="utf-8")
    (sdk / "scope.qq").write_text(
        "import std/island/data/_limit as limit\ncap(n uint=limit.MAX) uint: n\n", encoding="utf-8"
    )
    (sdk / "partial.qq").write_text(
        "const _BIG byte=300\nconst _NEXT=_BIG+1\nconst _ROW=9\n"
        "view(n uint=_NEXT, k uint=_ROW) uint: k\n", encoding="utf-8"
    )
    text = checked(qq, sdk, "std", "partial", "api")
    if "view(n = _NEXT, k = 9) uint" not in text or signatures(39)[0] not in text:
        raise AssertionError(text)
    with session(qq, root, std=sdk) as query:
        for size in ("31", "limit.MAX", "31"):
            if size == "limit.MAX":
                boundary.write_text('src="data"\n', encoding="utf-8")
            else:
                boundary.unlink(missing_ok=True)
            row = same(query, "find scope.cap()")["out"][0]
            if row["sig"] != f"cap(n = {size}) uint":
                raise AssertionError(row)


def linked_errors(qq, seed, root):
    sdk = root / "contracts"
    sdk.mkdir()
    size = sdk / "_size.qq"
    source = sdk / "_errors.qq"
    source.write_text(
        "import std/_size: LEN\ntype _Inner=small(byte[LEN])\n"
        "type _Detail=bad(fn() uint!_Inner)|gone\n"
        "type Fault=_Detail|busy\ntype Omit=gone\n", encoding="utf-8",
    )
    (sdk / "_relay.qq").write_text("pub import std/_errors: Fault, Omit\n", encoding="utf-8")
    (sdk / "_worker.qq").write_text(
        "import std/_relay: Fault, Omit\nsend() uint!Fault-Omit: 1\n", encoding="utf-8",
    )
    (sdk / "api.qq").write_text(
        "import std/_relay as err\npub import std/_worker: send\ntype Fault=bad(str)\n"
        "read() uint!err.Fault-err.Omit: 1\nown() uint!Fault: 2\n", encoding="utf-8",
    )

    def expect(row, n):
        if row.get("errs") != ["bad", "busy"] or row.get("err_payloads") != {"bad": f"fn() uint!small(byte[{n}])"}:
            raise AssertionError(row)

    size.write_text("pkg const LEN=4\n", encoding="utf-8")
    queries = ["api.read()", "api.send()"]
    for exe in (qq, seed):
        mods = json.loads(checked(exe, sdk, "std", "--json", "api"))["modules"]
        if [m["name"] for m in mods] != ["api"]:
            raise AssertionError(mods)
        remote, local = mods[0]["fns"]
        expect(remote, 4)
        if local.get("err_payloads") != {"bad": "str"}:
            raise AssertionError(local)
        for group in find(exe, sdk, ",".join(queries)):
            expect(group["hits"][0], 4)
        rows = {row["name"]: row for row in find(exe, sdk, "api")}
        for name in ("read", "send"):
            expect(rows[name], 4)
        if rows["own"].get("err_payloads") != {"bad": "str"}:
            raise AssertionError(rows)

    with session(qq, root, std=sdk) as query:
        for n in (4, 7):
            size.write_text(f"pkg const LEN={n}\n", encoding="utf-8")
            for q in queries:
                expect(same(query, "find " + q)["out"][0], n)
        source.write_text("type Fault=empty|gone\ntype Omit=gone\n", encoding="utf-8")
        for q in queries:
            row = same(query, "find " + q)["out"][0]
            if row.get("errs") != ["empty"] or "err_payloads" in row:
                raise AssertionError(row)

        (sdk / "_other.qq").write_text("type Fault=other(str)\n", encoding="utf-8")
        (sdk / "_relay.qq").write_text(
            "pub import std/_errors: Fault, Omit\npub import std/_other: Fault\n", encoding="utf-8",
        )
        for q, tag in zip(queries, ("err.Fault", "Fault"), strict=True):
            row = same(query, "find " + q)["out"][0]
            if row.get("errs") != [tag] or "err_payloads" in row:
                raise AssertionError(row)


def check(qq, qqc, root):
    sdk = root / "std"
    write_sdk(sdk)
    seed = seed_copy(root, qqc, forward_to=qq)
    signature_values(qq, seed, root)
    linked_errors(qq, seed, root)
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
