#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check SDK docs for symbols exposed by selective public imports."""

import argparse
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


def check(qq, qqc, root):
    sdk = root / "std"
    sdk.mkdir()
    (sdk / "leaf.qq").write_text(LEAF, encoding="utf-8")
    for name in ("left", "right"):
        (sdk / f"{name}.qq").write_text(f"pub import std/leaf: {IMPORTS}\n", encoding="utf-8")
    (sdk / "facade.qq").write_text(
        f"pub import std/left: {IMPORTS}\n"
        f'pub import "./right.qq": {IMPORTS}\n'
        "Ticket<T>.facade_only(): _=0\n",
        encoding="utf-8",
    )
    (sdk / "override.qq").write_text(
        "pub import std/facade: Ticket\nTicket<T>.get() bool: true\n",
        encoding="utf-8",
    )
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
        assert wide_card == "std/wide\n  ping() uint\n+3 more. qq doc --compact --all std/wide", wide_card
        wide_full = checked(exe, "doc", "--compact", "--all", "std/wide")
        assert len(wide_full.splitlines()) == 5 and f"{wide}.read() uint" in wide_full, wide_full

        for name in ("spare", "Ticket._private", "Ticket.unknown"):
            missing = run(exe, sdk, "doc", "std/facade." + name)
            assert (missing.returncode, missing.stdout) == (2, ""), missing
            assert f"public symbol not found: std/facade.{name}" in missing.stderr, missing


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("qq", "qqc"):
        parser.add_argument(f"--{flag}", type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-doc-reexports-") as temp:
        check(args.qq, args.qqc, Path(temp))
    print("SDK re-export documentation checks passed")
