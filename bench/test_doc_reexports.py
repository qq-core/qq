#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check SDK docs for symbols exposed by selective public imports."""

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile

from seed_fixture import seed_copy
from test_introspection import run

LEAF = """/// Errors when restoring a ticket.
type Fault = bad | missing
/// Restore the next ticket.
read(id uint) uint!Fault uses io:
 if id==0: fail missing
 id
/// Retain a ticket.
struct Ticket<T>: value T
/// Return the retained value.
Ticket<T>.get() T: value
Ticket<T>._private() T: value
enum State: Ready, Busy
iface Sink: write(id uint) bool uses io
extern "native_count" count() uint uses io
spare() uint: 7
"""
IMPORTS = "Fault, read, Ticket, State, Sink, count"
CALLER = """import std/facade as tickets
state() tickets.State: tickets.State.Ready
value(t const *tickets.Ticket<uint>) uint: t.get()
forward(id uint) uint!tickets.Fault uses io: tickets.read(id)?
"""


class Fragments(HTMLParser):
    def __init__(self, page):
        super().__init__()
        self.sections = []
        self.articles = []
        self.feed(page)

    def handle_starttag(self, tag, attrs):
        if tag in ("section", "article"):
            ids = self.sections if tag == "section" else self.articles
            ids.append(dict(attrs)["id"])


def check_module_listings(checked, root):
    paths = ("std/left", "./right.qq")
    text = checked("std", "facade")
    for path in paths:
        assert f'pub import "{path}": {IMPORTS}' in text, text
    assert "std/leaf" not in text and "spare" not in text, text
    mod, = json.loads(checked("std", "--json", "facade"))["modules"]
    assert mod["reexports"] == [{"path": path, "items": IMPORTS.split(", ")} for path in paths], mod
    unresolved = checked("std", "unresolved")
    assert 'pub import "std/_missing": unavailable' in unresolved, unresolved

    md = checked("doc", "std/facade")
    assert md == checked("doc", "--no-deps", "std/facade")
    assert md.startswith("# facade\n") and md.count("\n# ") == 0, md
    read = "### `read(id) uint!bad|missing uses io`\nRestore the next ticket."
    get = "### `Ticket<T>.get() T`\nReturn the retained value."
    assert md.count(read) == md.count(get) == 1 and "native_count" in md, md
    assert not any(s in md for s in ("spare", "_private", str(root))), md

    page = checked("doc", "--html", "std/facade")
    assert page == checked("doc", "--html", "--no-deps", "std/facade")
    links = Fragments(page)
    section, = links.sections
    for name in ("read", "Ticket.get"):
        assert links.articles.count(f"{section}.{name}") == 1, links.articles
        assert f"href='#{section}.{name}'" in page, page
    assert all(anchor.startswith(section + ".") for anchor in links.articles), links.articles
    assert "Restore the next ticket." in page and "Return the retained value." in page, page
    assert not any(s in page for s in ("std/leaf", "spare", "_private", str(root))), page

    full = checked("doc", "--deps", "std/facade")
    assert full.count(read) == full.count(get) == 1 and "# leaf\n" in full, full
    all_links = Fragments(checked("doc", "--html", "--deps", "std/facade"))
    for suffix in (".read", ".Ticket.get"):
        owner, = (anchor for anchor in all_links.articles if anchor.endswith(suffix))
        assert owner != section + suffix, all_links.articles

    override = checked("doc", "--no-deps", "std/override")
    assert override.count("### `Ticket<T>.get() bool`") == 1, override
    assert "### `Ticket<T>.get() T`" not in override, override


def check_hints(exe, sdk):
    for selector, suggestion in (
        ("facade.raed", "facade.read"),
        ("facade.Ticket<uint>.gte", "facade.Ticket.get"),
        ("facade.Tciket.value", "facade.Ticket.value"),
        ("facade.State.Bsuy", "facade.State.Busy"),
        ("facade.Sink.wirte", "facade.Sink.write"),
        ("override.Ticket.gte", "override.Ticket.get"),
        ("facade.real", None),
        ("facade.sapre", None),
        ("facade.Ticket._pirvate", None),
    ):
        arg = "std/" + selector
        expected = f"qq doc: public symbol not found: {arg}\n"
        if suggestion:
            expected += f"Did you mean std/{suggestion}?\n"
        result = run(exe, sdk, "doc", "--compact", arg)
        assert (result.returncode, result.stdout, result.stderr) == (2, "", expected), (arg, result)


def check(qq, qqc, root):
    sdk = root / "std"
    sdk.mkdir()
    (sdk / "leaf.qq").write_text(LEAF, encoding="utf-8")
    for name in ("left", "right"):
        (sdk / f"{name}.qq").write_text(f"pub import std/leaf: {IMPORTS}\n", encoding="utf-8")
    (sdk / "facade.qq").write_text(
        "import std/leaf: spare\n"
        f"pub import std/left: {IMPORTS}\n"
        f'pub import "./right.qq": {IMPORTS}\n'
        "Ticket<T>.facade_only(): _=0\n"
        "reap() uint: 1\n",
        encoding="utf-8",
    )
    (sdk / "override.qq").write_text(
        "pub import std/facade: Ticket\nTicket<T>.get() bool: true\n",
        encoding="utf-8",
    )
    (sdk / "unresolved.qq").write_text("pub import std/_missing: unavailable\n", encoding="utf-8")
    wide = "Wide" + "x" * 1550
    (sdk / "wide_leaf.qq").write_text(
        f"struct {wide}: value uint\n{wide}.read() uint: value\n{wide}.is_zero() bool: value==0\n",
        encoding="utf-8",
    )
    (sdk / "wide.qq").write_text(f"pub import std/wide_leaf: {wide}\nping() uint: 1\n", encoding="utf-8")
    caller = root / "client.qq"
    caller.write_text(CALLER, encoding="utf-8")
    seed = seed_copy(root, qqc, forward_to=qq)

    def checked(exe, *args):
        result = run(exe, sdk, *args)
        assert result.returncode == 0 and not result.stderr, (args, result)
        return result.stdout

    for exe in (qq, seed):
        checked(exe, "check", str(caller))
        read = checked(exe, "doc", "std/leaf.read")
        assert "Effects: io\nError triggers: bad, missing\nDocumentation: Restore the next ticket." in read
        direct = checked(exe, "doc", "std/facade.read")
        assert read == direct
        assert checked(exe, "doc", "std/facade.Ticket.facade_only") == "Signature: Ticket<T>.facade_only()\n\n"

        tokens = ("Fault", "Ticket", "Ticket<uint>.get", "Ticket.value", "State.Busy", "Sink.write", "count")
        batch = tuple("std/facade." + token for token in tokens)
        cards = tuple(checked(exe, "doc", "std/leaf." + token) for token in tokens)
        for flags in ((), ("--compact",)):
            expected = "".join(f"{query}\n{card}" for query, card in zip(batch, cards))
            assert checked(exe, "doc", *flags, *batch) == expected
        cards = checked(exe, "doc", "--compact", "std/facade", "std/override", "std/wide").strip().split("\n\n")
        facade, override, wide_card = cards
        full = checked(exe, "doc", "--compact", "--all", "std/facade")
        assert facade == full.strip(), (facade, full)
        for sig in ("type Fault=bad|missing", "read(id) uint!bad|missing uses io", "struct Ticket<T>",
                    "enum State", "iface Sink", "Ticket<T>.get() T", "Ticket<T>.facade_only()",
                    'extern "native_count" count() uint uses io'):
            assert facade.count(sig) == 1, (sig, facade)
        assert not any(name in facade for name in ("spare", "_private")), facade

        assert override.count("Ticket<T>.get()") == 1 and "Ticket<T>.get() bool" in override, override
        assert checked(exe, "doc", "std/override.Ticket.get") == "Signature: Ticket<T>.get() bool\n\n"
        if wide_card.splitlines() != [
            "std/wide", "  ping() uint",
            "+3 more. qq doc std/wide.<symbol> or qq doc --compact --all std/wide",
        ]:
            raise AssertionError(wide_card)
        wide_full = checked(exe, "doc", "--compact", "--all", "std/wide")
        assert len(wide_full.splitlines()) == 5 and f"{wide}.read() uint" in wide_full, wide_full

        for name in ("spare", "Ticket._private", "Ticket.unknown"):
            missing = run(exe, sdk, "doc", "std/facade." + name)
            assert (missing.returncode, missing.stdout) == (2, ""), missing
            assert f"public symbol not found: std/facade.{name}" in missing.stderr, missing
        check_module_listings(lambda *args: checked(exe, *args), root)
        check_hints(exe, sdk)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("qq", "qqc"):
        parser.add_argument(f"--{flag}", type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-doc-reexports-") as temp:
        check(args.qq, args.qqc, Path(temp))
    print("SDK re-export documentation checks passed")
