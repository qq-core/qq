#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check SDK docs for symbols exposed by selective public imports."""

import argparse
from html.parser import HTMLParser
import json
from pathlib import Path
import tempfile

from seed_fixture import seed_copy
from test_introspection import card_signatures, run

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
        if not (f'pub import "{path}": {IMPORTS}' in text):
            raise AssertionError(text)
    if not ("std/leaf" not in text and "spare" not in text):
        raise AssertionError(text)
    mod, = json.loads(checked("std", "--json", "facade"))["modules"]
    if not (mod["reexports"] == [{"path": path, "items": IMPORTS.split(", ")} for path in paths]):
        raise AssertionError(mod)
    unresolved = checked("std", "unresolved")
    if not ('pub import "std/_missing": unavailable' in unresolved):
        raise AssertionError(unresolved)

    md = checked("doc", "std/facade")
    if not (md == checked("doc", "--no-deps", "std/facade")):
        raise AssertionError()
    if not (md.startswith("# facade\n") and md.count("\n# ") == 0):
        raise AssertionError(md)
    read = "### `read(id) uint!bad|missing uses io`\nRestore the next ticket."
    get = "### `Ticket<T>.get() T`\nReturn the retained value."
    if not (md.count(read) == md.count(get) == 1 and "native_count" in md):
        raise AssertionError(md)
    if not (not any(s in md for s in ("spare", "_private", str(root)))):
        raise AssertionError(md)

    page = checked("doc", "--html", "std/facade")
    if not (page == checked("doc", "--html", "--no-deps", "std/facade")):
        raise AssertionError()
    links = Fragments(page)
    section, = links.sections
    for name in ("read", "Ticket.get"):
        if not (links.articles.count(f"{section}.{name}") == 1):
            raise AssertionError(links.articles)
        if not (f"href='#{section}.{name}'" in page):
            raise AssertionError(page)
    if not (all(anchor.startswith(section + ".") for anchor in links.articles)):
        raise AssertionError(links.articles)
    if not ("Restore the next ticket." in page and "Return the retained value." in page):
        raise AssertionError(page)
    if not (not any(s in page for s in ("std/leaf", "spare", "_private", str(root)))):
        raise AssertionError(page)

    full = checked("doc", "--deps", "std/facade")
    if not (full.count(read) == full.count(get) == 1 and "# leaf\n" in full):
        raise AssertionError(full)
    all_links = Fragments(checked("doc", "--html", "--deps", "std/facade"))
    for suffix in (".read", ".Ticket.get"):
        owner, = (anchor for anchor in all_links.articles if anchor.endswith(suffix))
        if not (owner != section + suffix):
            raise AssertionError(all_links.articles)

    override = checked("doc", "--no-deps", "std/override")
    if not (override.count("### `Ticket<T>.get() bool`") == 1):
        raise AssertionError(override)
    if not ("### `Ticket<T>.get() T`" not in override):
        raise AssertionError(override)


def check_hidden_deps(checked, root):
    read = "### `read(id) uint!bad|missing uses io`\nRestore the next ticket."
    get = "### `Ticket<T>.get() T`\nReturn the retained value."
    local = str(root / "api.qq")
    for args in (("--deps", "std/public_api"), (local,), ("--no-std", local)):
        text = checked("doc", *args)
        page = checked("doc", "--html", *args)
        links = Fragments(page)
        if len(links.sections) != 1 or text.count(read) != 1 or text.count(get) != 1:
            raise AssertionError((args, text, links.sections))
        for name in ("read", "Ticket.get"):
            if links.articles.count(f"{links.sections[0]}.{name}") != 1:
                raise AssertionError((args, links.articles))
        if any(s in text or s in page for s in ("_impl", "_bridge", "spare", "_private")):
            raise AssertionError((args, text, links.articles))
    # Removing a public module must leave the signature independent of unrelated aliases.
    public = str(root / "front.qq")
    for args in ((), ("--no-deps",)):
        text = checked("doc", "--no-std", *args, public)
        if "### `read<T>(v T) T!bad|missing`" not in text:
            raise AssertionError((args, text))
    outer = str(root / "_work" / "outer.qq")
    nested = checked("doc", "--deps", outer)
    if nested.count("### `take() uint`") != 2 or "# via\n" not in nested or "spare" in nested:
        raise AssertionError(nested)
    sub = root / "_work" / "sub"
    named, bare = (str(sub / f"{mod}.qq") for mod in ("named", "bare"))
    for paths in ((named, bare), (bare, named)):
        listing = checked("doc", "--deps", *paths)
        for mod, expected in (("named", "Fault"), ("bare", "bad|missing")):
            section = listing.split(f"# {mod}\n")[-1].split("\n# ")[0]
            if f"### `read<T>(v T) T!{expected}`" not in section:
                raise AssertionError(listing)
    qualified = str(sub / "qualified.qq")
    for flag in ("--deps", "--no-deps"):
        text = checked("doc", flag, qualified)
        if ("### `call<T>(v T) T!bad|missing`" not in text or "src.Fault" in text
                or "### `keep<T>(v T) T!named.Fault`" not in text):
            raise AssertionError((flag, text))
    bridge = str(sub / "_detail" / "bridge.qq")
    for paths in ((outer, bridge), (bridge, outer)):
        listing = checked("doc", "--deps", *paths)
        if "spare" in listing or "# bridge\n" not in listing:
            raise AssertionError(listing)
    if "### `spare() uint`" not in checked("doc", "--deps", "std/_impl"):
        raise AssertionError("explicit module missing")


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
        if not ((result.returncode, result.stdout, result.stderr) == (2, "", expected)):
            raise AssertionError((arg, result))


def check(qq, qqc, root):
    sdk = root / "std"
    sdk.mkdir()
    (sdk / "leaf.qq").write_text(LEAF, encoding="utf-8")
    (sdk / "lib.qq").write_text("type Fault=bad|missing\nread<T>(v T) T!Fault: v\n", encoding="utf-8")
    (root / "front.qq").write_text("pub import std/lib: read\n", encoding="utf-8")
    project = root / "_work"
    leaf = project / "sub" / "_detail"
    leaf.mkdir(parents=True)
    (leaf / "parts.qq").write_text(
        "type Fault=bad|missing\nread<T>(v T) T!Fault: v\ntake() uint: 1\nspare() uint: 2\n", encoding="utf-8")
    for mod, items in (("named", "Fault, read"), ("bare", "read")):
        (leaf.parent / f"{mod}.qq").write_text(
            f'pub import "./_detail/parts.qq": {items}\n', encoding="utf-8")
    (leaf.parent / "qualified.qq").write_text(
        'import "./_detail/parts.qq" as src\nimport "./named.qq"\n'
        'call<T>(v T) T!src.Fault: v\nkeep<T>(v T) T!named.Fault: v\n', encoding="utf-8")
    (leaf / "bridge.qq").write_text('pub import "./parts.qq": take\n', encoding="utf-8")
    (leaf.parent / "via.qq").write_text('pub import "./_detail/parts.qq": take\n', encoding="utf-8")
    (project / "outer.qq").write_text('pub import "./sub/via.qq": take\n', encoding="utf-8")
    (sdk / "_impl.qq").write_text(LEAF, encoding="utf-8")
    (sdk / "_bridge.qq").write_text("pub import std/_impl: Ticket, read\n", encoding="utf-8")
    for path in (sdk / "public_api.qq", root / "api.qq"):
        path.write_text("pub import std/_bridge: Ticket, read\n", encoding="utf-8")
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
        if not (result.returncode == 0 and not result.stderr):
            raise AssertionError((args, result))
        return result.stdout

    for exe in (qq, seed):
        checked(exe, "check", str(caller))
        read = checked(exe, "doc", "std/leaf.read")
        if not ("Effects: io\nError triggers: bad, missing\nDocumentation: Restore the next ticket." in read):
            raise AssertionError()
        direct = checked(exe, "doc", "std/facade.read")
        if not (read == direct):
            raise AssertionError()
        method = checked(exe, "doc", "std/facade.Ticket.facade_only")
        note = "Check the call with qq check before using a const *Ticket receiver."
        if method != f"Signature: Ticket<T>.facade_only()\n{note}\n\n":
            raise AssertionError(method)

        tokens = ("Fault", "Ticket", "Ticket<uint>.get", "Ticket.value", "State.Busy", "Sink.write", "count")
        batch = tuple("std/facade." + token for token in tokens)
        cards = tuple(
            checked(exe, "doc", "std/leaf." + token)
            .replace("qq doc 'std/leaf.Ticket<T>'", "qq doc 'std/facade.Ticket<T>'")
            for token in tokens
        )
        for flags in ((), ("--compact",)):
            expected = "".join(f"{query}\n{card}" for query, card in zip(batch, cards))
            if not (checked(exe, "doc", *flags, *batch) == expected):
                raise AssertionError()
        cards = checked(exe, "doc", "--compact", "std/facade", "std/override", "std/wide").strip().split("\n\n")
        facade, override, wide_card = cards
        full = checked(exe, "doc", "--all", "std/facade")
        if facade != "\n".join(card_signatures(full)):
            raise AssertionError((facade, full))
        for sig in ("type Fault=bad|missing", "read(id) uint!bad|missing uses io", "struct Ticket<T>",
                    "enum State", "iface Sink", "Ticket<T>.get() T", "Ticket<T>.facade_only()",
                    'extern "native_count" count() uint uses io'):
            if not (facade.count(sig) == 1):
                raise AssertionError((sig, facade))
        if not (not any(name in facade for name in ("spare", "_private"))):
            raise AssertionError(facade)

        if not (override.count("Ticket<T>.get()") == 1 and "Ticket<T>.get() bool" in override):
            raise AssertionError(override)
        if checked(exe, "doc", "std/override.Ticket.get") != f"Signature: Ticket<T>.get() bool\n{note}\n\n":
            raise AssertionError()
        if wide_card.splitlines() != [
            "std/wide", "  ping() uint",
            f"  {wide}.read() uint", f"  {wide}.is_zero() bool",
            "+1 more.", "qq doc --all std/wide",
        ]:
            raise AssertionError(wide_card)
        wide_full = checked(exe, "doc", "--compact", "--all", "std/wide")
        if not (len(wide_full.splitlines()) == 5 and f"{wide}.read() uint" in wide_full):
            raise AssertionError(wide_full)

        for name in ("spare", "Ticket._private", "Ticket.unknown"):
            missing = run(exe, sdk, "doc", "std/facade." + name)
            if not ((missing.returncode, missing.stdout) == (2, "")):
                raise AssertionError(missing)
            if not (f"public symbol not found: std/facade.{name}" in missing.stderr):
                raise AssertionError(missing)
        for verify in (check_module_listings, check_hidden_deps):
            verify(lambda *args: checked(exe, *args), root)
        check_hints(exe, sdk)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("qq", "qqc"):
        parser.add_argument(f"--{flag}", type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-doc-reexports-") as temp:
        check(args.qq, args.qqc, Path(temp))
    print("SDK re-export documentation checks passed")
