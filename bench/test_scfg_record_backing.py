#!/usr/bin/env python3
"""Check which local backs a returned view after replacing a record field."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .test_scfg_tuple_returns import sites
else:
    from scfg_test_args import parse_compilers
    from test_scfg_tuple_returns import sites


def owned_enum_cases():
    page = "struct Page: buf Vec<byte>, part []byte"
    packet = "enum Packet: Data(Page)"
    start = ["main() uses alloc:", " p = Page{}", " p.part = p.buf.as_slice()"]
    unpack = [" packet = Packet.Data(p)", " match packet:", "  Data(x):"]
    grow, read = "   x.buf.reserve(2)", "   _ = x.part.len"

    def sample(label, lines, error=None):
        return "payload_" + label, "\n".join(lines) + "\n", [("E130", *error)] if error else []

    top = [page, packet, *start]
    yield sample("move", [*top, *unpack, read])
    yield sample("write", [*top, *unpack, grow, read], (10, 8, 5, 11, 9, 4))
    yield sample("renew", [*top, *unpack, grow, "   x.part = x.buf.as_slice()", read])
    yield sample("stale", [*top, " p.buf.reserve(1)", *unpack, read], (10, 8, 5, 11, 6, 2))
    yield sample("alias", [*top, " saved = p.part", *unpack, grow, "   _ = saved.len"],
                 (11, 8, 5, 11, 7, 23))

    identity = [page, packet, "forward(v Packet) Packet: v", *start,
                " match forward(Packet.Data(p)):", "  Data(x):"]
    yield sample("forward", [*identity, read])
    yield sample("forward_write", [*identity, grow, read], (10, 8, 6, 11, 9, 4))

    # The same binding occupies different positions in the two alternatives.
    pair = [page, "enum Pair: First(Page,Page), Other(Page,Page)", *start,
            " packet = Pair.Other(Page{}, p)", " match packet:", "  First(x,y) | Other(y,x):"]
    yield sample("sibling", [*pair, "   y.buf.reserve(2)", read])
    yield sample("alternate", [*pair, grow, read], (10, 8, 5, 11, 9, 4))
    nested = [page, packet, "enum Mail: Wrap(Packet)", *start, unpack[0],
              " m = Mail.Wrap(packet)", " match m:", "  Wrap(t):", "   match t:", "    Data(x):"]
    yield sample("nested", [*nested, "  " + grow, "  " + read], (14, 10, 6, 11, 13, 6))

    # The last distinct slot precedes the shared overflow slot.
    spare = ",".join(["uint"] * 29)
    edge = [page, f"enum Item: Spare({spare}), Chosen(Page)", *start,
            " match Item.Chosen(p):", "  Chosen(x):", grow, read, "  _: _ = 0"]
    yield sample("last_slot", edge, (9, 8, 5, 11, 8, 4))


def cases():
    yield from owned_enum_cases()
    for ty, field, mode in (("str", "", "join"), ("[]uint", ".pair", "join"),
                            ("bytes", "", "copy"), ("str", "", "replace")):
        array = ty == "[]uint"
        args = "f,g bool" if mode != "replace" else "f bool"
        effect = "" if array else " uses alloc,mem" if ty == "bytes" else " uses alloc"
        lines = [] if array else ["import std/str"]
        lines.append(f"struct Pair: left,right {ty}")
        if field:
            lines.extend(["struct Outer: pair Pair", f"make(x,y {ty}) Outer: Outer{{Pair{{x,y}}}}"])
        else:
            body = "Pair{right=y left=x}"
            if mode == "copy":
                body = f"\n r={body}\n saved=r\n saved"
            lines.append(f"make(x,y {ty}) Pair:" + (body if mode == "copy" else " " + body))
        lines.append(f"run({args}) uint{effect}:")
        for owner in "abcd":
            lines.append(f" {owner}=[1,2]" if array else f' use {owner}=str.buf_from("{owner}")')
        views = [f"{x}[..]" if array else f"{x}.as_str()" for x in "abcd"]
        if ty == "bytes":
            views = [f"bytes({v})" for v in views]
        a, b, c, d = views
        update = "" if mode == "replace" else "if g: "
        lines.extend([f" s={a}", f" if f: s={b}", f" r=make(y={d},x=s)",
                      f" {update}r{field}.left={c}", f" v=r{field}.left"])
        for owner in "abcd":
            mutation = f" {owner}[0]=0" if array else f' {owner}.push("more")'
            source = "\n".join([*lines, mutation, " v.len", ""])
            end = len(source.splitlines())
            expected = []
            if owner in ("c" if mode == "replace" else "abc"):
                part = owner + ("[..]" if array else ".as_str()")
                line, col = next((i, row.index(part) + 1) for i, row in enumerate(source.splitlines(), 1) if part in row)
                expected = [("E130", end, 2, line, col, end - 1, 2)]
            yield f"{'array' if array else ty}_{mode}_{owner}", source, expected


def main():
    tools, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_backing_") as folder:
        for total, (name, code, expected) in enumerate(cases(), 1):
            path = Path(folder) / f"{name}.qq"
            path.write_text(code, encoding="utf-8")
            results = [sites(tool, path) for tool in tools]
            if all(rows == expected for rows in results):
                passed += 1
            else:
                print("FAIL", name, results, "expected", expected)
    print(f"Record backing passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
