#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact method notes against the const-receiver rule."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def check(qq, sdk, root):
    def run(command, *args, std=sdk, status=0):
        result = subprocess.run(
            [qq, command, *args], cwd=root, env=dict(os.environ, QQ_STD=str(std)),
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == status and not result.stderr, (command, args, result)
        return result.stdout

    def witness(imports, definition, std=sdk, rejected=False):
        src = root / "receiver.qq"
        src.write_text(f"{imports}\n{definition}\n", encoding="utf-8")
        data = json.loads(run("check", "--json", src, std=std, status=int(rejected)))
        assert data["ok"] != rejected, data
        if rejected:
            assert [row["code"] for row in data["errors"]] == ["E114"], data

    def card(query, signature, receiver=None, std=sdk):
        output = run("doc", query, std=std)
        assert output.startswith(f"Signature: {signature}\n"), output
        notes = [line for line in output.splitlines() if line.startswith(("Accepts a const *", "A const *"))]
        assert notes == ([] if receiver is None else [receiver]), output
        return output

    find = "std/regex.Regex.find_from"
    close = "std/regex.Regex.close"
    allowed = "Accepts a const *Regex receiver."
    mutable = "A const *Regex receiver requires the mem effect."
    find_text = card(find, "Regex.find_from(s str, pos uint) ?Match uses alloc", allowed)
    close_text = card(close, "Regex.close() uses alloc", mutable)
    assert run("doc", find, close) == f"{find}\n{find_text}{close}\n{close_text}"
    witness("import std/regex", "read(r const *regex.Regex,s str) ?regex.Match uses alloc: r.find_from(s,0)")
    witness("import std/regex", "close(r const *regex.Regex) uses alloc: r.close()", rejected=True)
    witness("import std/regex", "close(r const *regex.Regex) uses alloc mem: r.close()")

    handle = "std/par.SharedLock"
    const = "Accepts a const *SharedLock receiver."
    for name in ("mutate", "with_mut"):
        detail = run("doc", f"{handle}.{name}")
        if const not in detail.splitlines():
            raise AssertionError(detail)
    methods = run("doc", handle)
    for name in ("set", "mutate", "with_mut", "with", "wait_while", "close"):
        match = [line for line in methods.splitlines() if line.startswith(f"  SharedLock<T>.{name}(")
                 or line.startswith(f"  SharedLock<T>.{name}<")]
        note = " [const receiver requires mem]" if name == "close" else " [accepts const receiver]"
        if len(match) != 1 or not match[0].endswith(note):
            raise AssertionError((name, methods))
    witness("import std/par", "update(h const *par.SharedLock<uint>) uint uses sync:\n"
            " h.mutate(|v| {*v+=1})\n"
            " h.with_mut(|v| *v)")
    witness("import std/par", "close(h const *par.SharedLock<uint>) uses alloc sync: h.close()", rejected=True)

    read_only = "Accepts a const *Vec receiver."
    exclusive = "A const *Vec receiver requires the mem effect."
    card("std/vec.Vec<uint>.get", "Vec<T>.get(i uint) T", read_only)
    popped = card("std/vec.Vec<[]uint>.pop", "Vec<T>.pop() ?T", exclusive)
    if "This card shows the generic declaration. Verify call effects with qq check." not in popped:
        raise AssertionError(popped)
    witness("import std/vec", "read(v const *vec.Vec<uint>) uint: v.get(0)")
    witness("import std/vec", "pop(v const *vec.Vec<[]uint>) ?[]uint: v.pop()", rejected=True)
    taken = run("doc", f"{handle}<uint>.take_last")
    if "A const *SharedLock receiver requires the mem effect." not in taken.splitlines():
        raise AssertionError(taken)
    witness("import std/par", "take(h const *par.SharedLock<uint>) ?uint uses alloc sync: h.take_last()", rejected=True)

    custom = root / "sdk"
    custom.mkdir()
    (custom / "counter.qq").write_text(
        "struct Counter: value uint\n"
        "Counter.read() uint: value\n"
        "Counter.clear(): self.value=0\n"
        "Counter.reset(): clear()\n"
        "struct Open<T>: value T\n"
        "Open<T>.read() T: value\n"
        "Open<T>.relay(x T): _write(self,x)\n"
        "_write<T>(dst *Open<T>,x T): dst.value=x\n"
        "Open<T>.blocked() T:\n"
        " _=read()\n"
        ' comptime_error("not available")\n'
        " value\n"
        "Open<T>.outer() T: blocked()\n"
        "struct DefaultClose: value uint\n"
        "DefaultClose.close(marker uint=0): _=marker\n"
        "fn_read() uint: 7\n",
        encoding="utf-8",
    )
    card("std/counter.Counter.read", "Counter.read() uint", "Accepts a const *Counter receiver.", std=custom)
    card("std/counter.Counter.reset", "Counter.reset()", "A const *Counter receiver requires the mem effect.", std=custom)
    card("std/counter.Open.read", "Open<T>.read() T", std=custom)
    box = "std/counter.Open<uint>"
    read = "Accepts a const *Open receiver."
    write = "A const *Open receiver requires the mem effect."
    unknown = "Check the call with qq check before using a const *Open receiver."
    notes = {f"{box}.outer": unknown, f"{box}.read": read, f"{box}.relay": write,
             "std/counter.Open<Missing>.relay": unknown, "std/counter.Open.read": unknown}
    singles = {q: run("doc", q, std=custom) for q in notes}
    for q, note in notes.items():
        if note not in singles[q].splitlines():
            raise AssertionError((q, singles[q]))
    # A rejected specialization affects its callers, without changing its own valid callees.
    for order in (list(notes), list(reversed(notes))):
        batch = run("doc", *order, std=custom)
        if batch != "".join(f"{q}\n{singles[q]}" for q in order):
            raise AssertionError(batch)
    rows = run("doc", box, std=custom).splitlines()
    if ("  Open<T>.read() T [accepts const receiver]" not in rows
            or "  Open<T>.relay(x T) [const receiver requires mem]" not in rows
            or "  Open<T>.outer() T [const?]" not in rows):
        raise AssertionError(rows)
    witness("import std/counter", "update(o const *counter.Open<uint>): o.relay(1)", std=custom, rejected=True)
    witness("import std/counter", "update(o *counter.Open<uint>): o.relay(1)", std=custom)
    card("std/counter.DefaultClose.close", "DefaultClose.close(marker uint = 0)", std=custom)
    card("std/counter.fn_read", "fn_read() uint", std=custom)
    group = run("doc", "std/counter.Counter", std=custom)
    if ("  Counter.read() uint [accepts const receiver]" not in group.splitlines()
            or "  Counter.reset() [const receiver requires mem]" not in group.splitlines()):
        raise AssertionError(group)
    witness("import std/counter", "read(c const *counter.Counter) uint: c.read()", std=custom)
    witness("import std/counter", "close(c const *counter.DefaultClose): c.close(9)", std=custom)
    witness("import std/counter", "reset(c const *counter.Counter): c.reset()", std=custom, rejected=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=lambda s: Path(s).resolve(), required=True)
    parser.add_argument("--std", type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-doc-receiver-") as path:
        check(args.qq, args.std, Path(path))
    print("receiver documentation agrees with checked const calls")


if __name__ == "__main__":
    main()
