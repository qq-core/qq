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
        if result.returncode != status or result.stderr:
            raise AssertionError((command, args, result))
        return result.stdout

    def witness(imports, definition, std=sdk, rejected=False):
        src = root / "receiver.qq"
        src.write_text(f"{imports}\n{definition}\n", encoding="utf-8")
        data = json.loads(run("check", "--json", src, std=std, status=int(rejected)))
        codes = [row["code"] for row in data.get("errors", [])]
        if data["ok"] == rejected or codes != (["E114"] if rejected else []):
            raise AssertionError(data)

    def card(query, signature, receiver=None, std=sdk):
        output = run("doc", query, std=std)
        prefixes = ("Accepts a const *", "A const *", "Taking a mutable result from a const *")
        notes = [line for line in output.splitlines() if line.startswith(prefixes)]
        if not output.startswith(f"Signature: {signature}\n") or notes != ([] if receiver is None else [receiver]):
            raise AssertionError(output)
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
    sort = "std/vec.Vec<uint>.sort_by_key"
    sort_note = "Check the call with qq check before using a const *Vec receiver."
    sorted_keys = run("doc", f"{sort}<uint>", f"{sort}<[]byte>", sort)
    if [line for line in sorted_keys.splitlines() if line in (exclusive, sort_note)] != [exclusive, sort_note, sort_note]:
        raise AssertionError(sorted_keys)
    witness("import std/vec", "sort(v const *vec.Vec<uint>): v.sort_by_key<uint>(|x| *x)", rejected=True)
    witness("import std/vec", "sort(v const *vec.Vec<uint>) uses mem: v.sort_by_key<uint>(|x| *x)")
    taken = run("doc", f"{handle}<uint>.take_last")
    if "A const *SharedLock receiver requires the mem effect." not in taken.splitlines():
        raise AssertionError(taken)
    witness("import std/par", "take(h const *par.SharedLock<uint>) ?uint uses alloc sync: h.take_last()", rejected=True)

    # Reading a scalar or keeping a const view is legal even when taking the mutable result is not.
    view = "Taking a mutable result from a const *Vec receiver requires the mem effect."
    for name in ("as_slice", "ref_mut", "at_mut"):
        detail = run("doc", f"std/vec.Vec<uint>.{name}")
        if view not in detail.splitlines() or read_only in detail or exclusive in detail:
            raise AssertionError(detail)
    for ty, expr in (("[]uint", "v.as_slice()"), ("*uint", "v.ref_mut(0)"), ("?*uint", "v.at_mut(0)")):
        witness("import std/vec", f"take(v const *vec.Vec<uint>) {ty}: {expr}", rejected=True)
    witness("import std/vec", "size(v const *vec.Vec<uint>) uint: v.as_slice().len")
    witness("import std/vec", "read(v const *vec.Vec<uint>) const *uint: v.ref_mut(0)")
    witness("import std/vec", "take(v const *vec.Vec<uint>) []uint uses mem: v.as_slice()")
    witness("import std/vec", "take(v *vec.Vec<uint>) []uint: v.as_slice()")
    get = "std/vec.Vec<[]uint>.get"
    if view not in run("doc", get).splitlines() or read_only not in run("doc", "std/vec.Vec<uint>.get"):
        raise AssertionError(get)
    witness("import std/vec", "take(v const *vec.Vec<[]uint>) []uint: v.get(0)", rejected=True)
    row = "Image.as_bytes() []byte [mutable result from const receiver requires mem]"
    for args in (("std/png.Image",), ("--all", "std/png")):
        if row not in run("doc", *args):
            raise AssertionError(args)
    witness("import std/png", "take(i const *png.Image) []byte: i.as_bytes()", rejected=True)

    custom = root / "sdk"
    custom.mkdir()
    (custom / "counter.qq").write_text(
        "struct Counter: value uint\n"
        "Counter.read() uint: value\n"
        "Counter.echo(p *uint) *uint: p\n"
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
        "struct Meter: value uint\n"
        "Meter.sample<K>(x K) uint:\n"
        " _=x\n"
        " if K.is_int: self.value+=1\n"
        ' if K.kind=="bool": comptime_error("unsupported key")\n'
        " value\n"
        "Meter.bump<K>() uint:\n"
        " if K.is_int:\n"
        "  m const *Meter=self\n"
        "  _=m.sample<uint>(1)\n"
        " value\n"
        "Meter.via<K>() uint: bump<K>()\n"
        "Meter._part<K>() byte[64/(K.size-1)]: []\n"
        "Meter.probe<K>() uint:\n"
        " if K.size==1: _=_part<K>()\n"
        " value\n"
        "fn_read() uint: 7\n",
        encoding="utf-8",
    )
    card("std/counter.Counter.read", "Counter.read() uint", "Accepts a const *Counter receiver.", std=custom)
    card("std/counter.Counter.echo", "Counter.echo(p *uint) *uint", "Accepts a const *Counter receiver.", std=custom)
    witness("import std/counter", "echo(c const *counter.Counter,p *uint) *uint: c.echo(p)", std=custom)
    card("std/counter.Counter.reset", "Counter.reset()", "A const *Counter receiver requires the mem effect.", std=custom)
    card("std/counter.Open.read", "Open<T>.read() T", std=custom)
    box = "std/counter.Open<uint>"
    read = "Accepts a const *Open receiver."
    write = "A const *Open receiver requires the mem effect."
    unknown = "Check the call with qq check before using a const *Open receiver."
    notes = {"std/counter.Open<[]uint>.read": view.replace("*Vec", "*Open"),
             f"{box}.outer": unknown, f"{box}.read": read, f"{box}.relay": write,
             "std/counter.Open<Missing>.relay": unknown, "std/counter.Open.read": unknown}
    # Only the method is generic. Its argument selects a different body in each instance.
    (custom / "key.qq").write_text(
        "struct Tag<T>: value T\nstruct _Hidden: x uint\nstruct Sized<T>: bytes byte[64/(T.size-1)]\n",
        encoding="utf-8",
    )
    (custom / "broken.qq").write_text("struct Token: n uint\nbad() uint: missing()\n", encoding="utf-8")
    owner = "std/counter.Meter"
    meter = f"{owner}.sample"
    accepts = "Accepts a const *Meter receiver."
    check_key = "Check the call with qq check before using a const *Meter receiver."
    notes.update({f"{meter}<uint>": "A const *Meter receiver requires the mem effect.",
                  f"{meter}<str>": accepts, f"{meter}<key.Tag<key.Tag<str>>>": accepts,
                  f"{meter}<bool>": check_key, f"{meter}<key._Hidden>": check_key,
                  f"{meter}<uint,str>": check_key, f"{meter}<Missing>": check_key,
                  f"{meter}<fn() uint!err>": accepts, f"{meter}<fn() uint!err(key._Hidden)>": check_key,
                  f"{meter}<key.Sized<byte>>": check_key, f"{meter}<key.Sized<uint>>": accepts,
                  f"{owner}.via<uint>": check_key, f"{owner}.via<str>": accepts,
                  f"{owner}.probe<byte>": check_key, f"{owner}.probe<uint>": accepts})
    witness("import std/counter", "read(m const *counter.Meter) uint: m.sample<str>(\"x\")", std=custom)
    witness("import std/counter", "add(m const *counter.Meter) uint: m.sample<uint>(1)", std=custom, rejected=True)
    witness("import std/counter", "call(m *counter.Meter) uint: m.via<uint>()", std=custom, rejected=True)
    singles = {q: run("doc", q, std=custom) for q in notes}
    for q, note in notes.items():
        if note not in singles[q].splitlines():
            raise AssertionError((q, singles[q]))
    # A rejected specialization affects its callers, without changing its own valid callees.
    for order in ([*notes, f"{meter}<uint>"], [*reversed(notes), f"{meter}<str>"]):
        batch = run("doc", *order, std=custom)
        if batch != "".join(f"{q}\n{singles[q]}" for q in order):
            raise AssertionError(batch)
    # Late signature and layout errors must leave unrelated notes and page order intact.
    page = "std/counter"
    order = [f"{owner}.probe<byte>", f"{meter}<key.Sized<byte>>", f"{owner}.via<str>"]
    mixed = run("doc", page, *order, page, std=custom)
    if mixed != run("doc", page, std=custom) + "\n" + "".join(f"{q}\n{singles[q]}" for q in order):
        raise AssertionError(mixed)
    # Unused or invalid method arguments cannot hide a valid request in the same batch.
    good = f"{meter}<key.Sized<uint>>"
    for suffix in ("Counter.read<broken.Token>", "Meter.sample<broken.Token,str>", "Meter.sample<broken.Token>"):
        query = f"std/counter.{suffix}"
        output = run("doc", good, query, good, std=custom)
        if output != f"{good}\n{singles[good]}{query}\n{run('doc', query, std=custom)}{good}\n{singles[good]}":
            raise AssertionError(output)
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
