#!/usr/bin/env python3
"""Check editor bindings for compound array lengths."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .lsp_harness import RENAME_CAPABILITIES, ROOT, _apply_rename_plan, _rename, require, server, span, units
else:
    from lsp_harness import RENAME_CAPABILITIES, ROOT, _apply_rename_plan, _rename, require, server, span, units


LEAF = """N=3
len=6
size=7
TEXT="xy"
const ITEMS uint[2]=[1,2]
enum Mode: first, N, len, size
"""
FACADE = """pub import leaf: N, len, size, TEXT, ITEMS, Mode
"""
MAIN = ("""import facade as api
import facade as Flag
import facade as Shape
import facade as T
import facade: N, TEXT, ITEMS
api="abcd"
enum Flag: first, N, len, size
struct Shape: slots uint
struct Value: N uint
straight(arg uint[api.N+1]) uint: arg.len
nested(arg uint[(api.N as uint)+N]) uint: arg.len
properties(a uint[api.len+1], b uint[api.size+1], c uint[Shape.size+1]) uint: a.len+b.len+c.len
lengths(a uint[TEXT.len+1], b uint[api.TEXT.len+1], c uint[ITEMS.len+1], d uint[api.ITEMS.len+1]) uint: a.len+b.len+c.len+d.len
variants(a uint[(Flag.N as uint)+1], b uint[(Flag.len as uint)+1], c uint[(Flag.size as uint)+1], """
        """d uint[(api.Mode.len as uint)+1], e uint[(api.Mode.size as uint)+1]) uint: a.len+b.len+c.len+d.len+e.len
intrinsics(a uint[umulh(api.N,N)+1], b uint[sizeof(Shape)+1]) uint: a.len+b.len
same(api Value, arg uint[api.N+1]) uint: api.N+arg.len
polymorph<T>(xs uint[T.size+1], val T, extra uint[api.size+1]) uint: xs.len+extra.len
main():
 _="é🙂"; local uint[(api.N as uint)+1]=[0,0,0,0]
 assert(local.len==4)
 assert(same(Value{N=5},local)==9)
 extra uint[8]=[0,0,0,0,0,0,0,0]
 assert(polymorph<byte>([0,0],1,extra)==10)
 assert(polymorph<uint>([0,0,0,0,0,0,0,0,0],1,extra)==17)
""")


def point(text, line_start, word, before="", token=0):
    row, = [i for i, line in enumerate(text.splitlines()) if line.startswith(line_start)]
    line = text.splitlines()[row]
    spelling = before + word
    lo = 0
    for _ in range(token + 1):
        lo = line.index(spelling, lo) + len(spelling)
    start = units(line[:lo - len(word)])
    return row, start


def check(qq, root):
    texts = {"leaf": LEAF, "facade": FACADE, "main": MAIN}
    uris = {}
    for name, text in texts.items():
        path = root / (name + ".qq")
        path.write_text(text)
        uris[name] = path.as_uri()
    main = uris["main"]

    def definition(file, line, word, before=""):
        row, at = point(texts[file], line, word, before)
        return {"uri": uris[file], "range": span(row, at, at + units(word))}

    def leaf(word, line=None, before=""):
        return definition("leaf", line or word + "=", word, before)

    def local(word, line, before=""):
        return definition("main", line, word, before)

    expected = (
        ("straight", "N", "api.", 0, leaf("N")),
        ("nested", "N", "api.", 0, leaf("N")),
        ("nested", "N", ")+", 0, leaf("N")),
        ("properties", "api", "", 0, local("api", "api=")),
        ("properties", "len", "api.", 0, None),
        ("properties", "size", "api.", 0, leaf("size")),
        ("properties", "size", "Shape.", 0, None),
        ("properties", "Shape", "[", 0, local("Shape", "struct Shape", "struct ")),
        ("lengths", "TEXT", "[", 0, leaf("TEXT")),
        ("lengths", "TEXT", "api.", 0, leaf("TEXT")),
        ("lengths", "ITEMS", "[", 0, leaf("ITEMS", "const ITEMS", "const ")),
        ("lengths", "ITEMS", "api.", 0, leaf("ITEMS", "const ITEMS", "const ")),
        ("variants", "N", "Flag.", 0, local("N", "enum Flag", ", ")),
        ("variants", "len", "Flag.", 0, local("len", "enum Flag", ", ")),
        ("variants", "size", "Flag.", 0, local("size", "enum Flag", ", ")),
        ("variants", "len", "Mode.", 0, leaf("len", "enum Mode", ", ")),
        ("variants", "size", "Mode.", 0, leaf("size", "enum Mode", ", ")),
        ("variants", "Mode", "api.", 0, leaf("Mode", "enum Mode", "enum ")),
        ("intrinsics", "N", "api.", 0, leaf("N")),
        ("intrinsics", "N", ",", 0, leaf("N")),
        ("intrinsics", "Shape", "sizeof(", 0, local("Shape", "struct Shape", "struct ")),
        ("same", "N", "api.", 0, leaf("N")),
        ("same", "N", "api.", 1, local("N", "struct Value", ": ")),
        ("polymorph", "T", "[", 0, local("T", "polymorph", "<")),
        ("polymorph", "size", "T.", 0, None),
        ("polymorph", "size", "api.", 0, leaf("size")),
        (' _="é🙂"', "N", "api.", 0, leaf("N")),
    )
    with server(qq, root, rootUri=root.as_uri(), capabilities=RENAME_CAPABILITIES) as client:
        require(not client.edit("Open", MAIN, 1, main), main)
        failures = []
        for line, word, before, nth, intended in expected:
            row, at = point(MAIN, line, word, before, nth)
            actual = client.definition(row, at, main)
            if actual != intended:
                failures.append((line, before + word, nth, actual, intended))
        require(not failures, failures)
        print(f"{len(expected)} compound bound definitions and controls agree")

        row, at = point(MAIN, "straight", "N", "api.")
        refs = client.call("textDocument/references", {
            "textDocument": {"uri": main}, "position": {"line": row, "character": at},
            "context": {"includeDeclaration": True},
        })
        wanted = [leaf("N"), definition("facade", "pub import leaf:", "N", ": "),
                  local("N", "import facade:", ": ")]
        for line, word, before, nth, intended in expected:
            if intended == leaf("N"):
                row, at = point(MAIN, line, word, before, nth)
                wanted.append({"uri": main, "range": span(row, at, at + 1)})
        require(len(refs) == len(wanted) and all(ref in refs for ref in wanted), (refs, wanted))
        print(f"{len(refs)} workspace references agree")

        sources = {uris[name]: text for name, text in texts.items()}
        versions = {uri: 1 if uri == main else None for uri in sources}
        cases = (
            ("N+1]", "WIDTH", {
                "leaf": LEAF.replace("N=3", "WIDTH=3"),
                "facade": FACADE.replace(": N,", ": WIDTH,"),
                "main": MAIN.replace(": N,", ": WIDTH,").replace("api.N", "api.WIDTH")
                            .replace("uint: api.WIDTH", "uint: api.N").replace(")+N]", ")+WIDTH]")
                            .replace(",N)+1]", ",WIDTH)+1]"),
            }),
            ("size+1]", "WIDTH_HINT", {
                "leaf": LEAF.replace("size=7", "WIDTH_HINT=7"),
                "facade": FACADE.replace(" size,", " WIDTH_HINT,"),
                "main": MAIN.replace("api.size+1", "api.WIDTH_HINT+1"),
            }),
            ('api="', "TEXT_LOCAL", {
                "main": MAIN.replace('api="', 'TEXT_LOCAL="').replace("[api.len+1]", "[TEXT_LOCAL.len+1]"),
            }),
        )
        for token, replacement, changes in cases:
            plan = _rename(client, MAIN, token, replacement, main)
            changed = _apply_rename_plan(plan, sources, versions)
            expected_sources = {uris[name]: changes.get(name, text) for name, text in texts.items()}
            require(changed == expected_sources, (token, changed, expected_sources))
        print(f"{len(cases)} bound renames leave separate fields, properties and module aliases unchanged")

        require(client.edit("Change", MAIN + "unfinished() uint: api.\n", 2, main), "missing diagnostic")
        for prefix, word in (("api.", "len"), ("Shape.", "size")):
            row, at = point(MAIN, "properties", word, prefix)
            require(client.definition(row, at, main) is None, prefix + word)
        row, at = point(MAIN, "variants", "N", "Flag.")
        require(client.definition(row, at, main) in (None, local("N", "enum Flag", ", ")), "Flag.N")
        require(not client.edit("Change", MAIN, 3, main), main)
        row, at = point(MAIN, "properties", "size", "api.")
        require(client.definition(row, at, main) == leaf("size"), "api.size")
        print("Incomplete edits keep ambiguous property names separate from module exports")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-lsp-array-bounds-") as tmp:
        check(args.qq.resolve(), Path(tmp))


if __name__ == "__main__":
    main()
