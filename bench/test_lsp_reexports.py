#!/usr/bin/env python3
"""Check editor lookups through selective public imports."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .lsp_harness import RENAME_CAPABILITIES, ROOT, _apply_rename_plan, _rename, require, span, units
    from .lsp_test_server import server
else:
    from lsp_harness import RENAME_CAPABILITIES, ROOT, _apply_rename_plan, _rename, require, span, units
    from lsp_test_server import server


SYMBOLS = "Row, Slot, N, MARK, Read, count, choose, len, size"
LEAF = """struct Row: n uint
struct Slot<T>: v T
N=3
MARK="ok"
type Read=missing|stale
/// Count one input.
count(input uint) uint: input+1
choose<T>(input T) T: input
unlisted() uint: 0
pkg package_only() uint: 0
len=4
size=4
"""
MAIN = """import facade as api
struct Batch: items api.Row[api.N]; next uint[api.N+1]
DEFAULT=api.N+1
through(a api.Slot<api.Row>) api.Row!api.Read: fail missing
pick(s str) uint: match s { api.MARK: 1; _: 0 }
main() uint:
 _="é🙂"; selected=api.choose<uint>
 api.count(input=selected(DEFAULT))
"""


def col(line, word):
    return units(line[:line.index(word)])


def navigation(client, texts, files, uri):
    leaf = (files["leaf"], LEAF.splitlines())
    lines = MAIN.splitlines()
    for row, spelling, word, decl, start in (
        (1, "api.Row", "Row", 0, 7),
        (1, "api.N", "N", 2, 0),
        (2, "api.N", "N", 2, 0),
        (3, "api.Slot", "Slot", 1, 7),
        (3, "api.Read", "Read", 4, 5),
        (4, "api.MARK", "MARK", 3, 0),
        (6, "api.choose", "choose", 7, 0),
        (7, "api.count", "count", 6, 0),
    ):
        at = col(lines[row], spelling) + len("api.")
        assert leaf[1][decl][start:start + len(word)] == word
        expected = {"uri": leaf[0], "range": span(decl, start, start + len(word))}
        hit = client.definition(row, at, uri)
        assert hit == expected, (spelling, hit, expected)
    at = col(lines[1], "api.N+1") + len("api.")
    assert client.definition(1, at, uri) == {"uri": leaf[0], "range": span(2, 0, 1)}
    at = col(lines[7], "api.count") + len("api.")
    hover = client.hover(7, at, uri)
    assert hover and "Count one input." in hover, hover
    sig = client.at("signatureHelp", 7, col(lines[7], "input"), uri)
    assert sig["signatures"][0]["label"] == "count(input uint) uint", sig
    refs = client.call("textDocument/references", {
        "textDocument": {"uri": uri}, "position": {"line": 7, "character": at},
        "context": {"includeDeclaration": True},
    })
    assert {r["uri"] for r in refs} == {files[x] for x in ("leaf", "left", "right", "facade", "main")}, refs
    assert len(refs) == 6, refs
    sources = {files[name]: text for name, text in texts.items() if name != "other"}
    versions = {path: 1 if path == uri else None for path in sources}
    for token, old, new in (("count(", "count", "measure"), ("N]", "N", "LENGTH")):
        edits = _rename(client, MAIN, token, new, uri)
        changed = _apply_rename_plan(edits, sources, versions)
        assert changed == {path: text.replace(old, new) for path, text in sources.items()}, changed


def completions(client, uri):
    cases = (
        ("import facade as api", "api.co", {"count"}, set()),
        ("import facade as api", "api.", {"count", "Row", "Read", "direct"}, {"unlisted", "package_only"}),
        ("import facade.*", "co", {"count"}, set()),
        ("import facade: count", "co", {"count"}, set()),
        ("import facade: Row", "co", set(), {"count"}),
        ("import left.*\nimport right.*", "co", {"count"}, set()),
        ("import facade.*\nimport other.*", "co", set(), {"count"}),
        ("import facade as api\nstruct Local: cost uint", "api.co", {"cost"}, {"count"}),
    )
    for v, (imports, expr, yes, no) in enumerate(cases, 2):
        block = "main() uint:\n api=Local{cost=7}\n " if "struct Local" in imports else "main() uint: "
        text = imports + "\n" + block + expr + "\n"
        client.edit("Change", text, v, uri)
        line = text.splitlines()[-1]
        items = client.at("completion", text.count("\n") - 1, units(line), uri)
        labels = {item["label"] for item in items}
        assert yes <= labels and not (no & labels), (imports, expr, yes, no, items)
        if "count" in yes:
            count, = [i for i in items if i["label"] == "count"]
            assert count["detail"] == "count(input uint) uint"
            assert count["documentation"] == "Count one input."


def partial(client, uri, leaf):
    text = "import facade: count\nmain() uint: facade.\n"
    assert client.edit("Change", text, 20, uri)
    expected = {"uri": leaf, "range": span(6, 0, 5)}
    before = client.definition(0, 15, uri)
    labels = client.labels(1, units(text.splitlines()[1]), uri)
    after = client.definition(0, 15, uri)
    assert before == expected == after, (before, expected, after)
    assert "count" in labels, labels


def reflected_properties(client, root, leaf):
    text = """import facade as api
import facade as Shape
api="ab"
struct Shape: x uint
DEFAULT=api.len+1
REFLECTED=Shape.size+1
struct Record: values uint[api.len+1], shape_bytes uint[Shape.size+1]
main() uint: DEFAULT+REFLECTED
"""
    uri = (root / "properties.qq").as_uri()
    assert not client.edit("Open", text, 1, uri)
    lines = text.splitlines()
    for row, spelling in ((4, "api.len"), (5, "Shape.size"), (6, "api.len"), (6, "Shape.size")):
        at = col(lines[row], spelling) + spelling.index(".") + 1
        found = client.definition(row, at, uri)
        assert found is None or found["uri"] != leaf, (spelling, found)


def _member_hover(client, uri, source, row, fragment, member, signature=None, doc=None):
    line = source.splitlines()[row]
    at = col(line, fragment) + fragment.index(member)
    expected = f"```qq\n{signature}\n```" if signature else None
    if doc:
        expected += "\n\n" + doc
    found = client.hover(row, at, uri)
    require(found == expected, (row, fragment, found, expected))


def field_hover(qq, root):
    local = """struct Local:
 /// The local count.
 count uint
struct Other:
 /// The other count.
 count uint
Other.get() uint: count
_read<T>(p T) uint: p.count
named(count uint) Local: Local{count=count}
shorthand(count uint) Local: Local{=count}
instantiate() { _=_read(Local{1}); _=_read(Other{2}) }
"""
    peer = """struct Meter<T>:
 /// The measured value.
 readonly reading T
 /// Shared by this package.
 pkg readonly detail uint
 /// Documents only the first field.
 low, high uint
struct _Result: value uint
make() _Result: _Result{7}
enum Selection<T>:
 /// Choose a value.
 Pick(value T), Empty
iface Reader:
 /// Read one value.
 read(x uint) uint uses io
"""
    source = """import nested/records
read(m records.Meter<uint>) uint { _="é🙂"; m.reading }
package_read(m records.Meter<uint>) uint: m.detail
grouped(m records.Meter<uint>) uint: m.low+m.high
through_factory() uint: records.make().value
through_use(use m records.Meter<uint>) uint: reading
one() records.Selection<uint>: records.Selection<uint>.Pick(1)
two() records.Selection<uint>: records.Selection<uint>.Empty
call(r records.Reader) uint uses io: r.read(1)
unwrap(x records.Selection<uint>) uint:
 match x:
  Pick(v): v
  .Empty: 0
"""
    main = root / "src/main.qq"
    records = root / "src/nested/records.qq"
    records.parent.mkdir(parents=True)
    (root / "qq.toml").write_text('name="app"\n', encoding="utf-8")
    main.write_text(source, encoding="utf-8")
    records.write_text(peer, encoding="utf-8")
    uri, local_uri = main.as_uri(), (main.parent / "local.qq").as_uri()
    with server(qq, root, rootUri=root.as_uri()) as client:
        errors = client.edit("Open", local, 1, local_uri)
        require(not errors, errors)
        for row, fragment, signature, doc in (
            (2, "count", "Local.count uint", "The local count."),
            (6, "count", "Other.count uint", "The other count."),
            (7, ".count", None, None),
            (8, "{count", "Local.count uint", "The local count."),
            (8, "=count", None, None),
            (9, "=count", None, None),
        ):
            _member_hover(client, local_uri, local, row, fragment, "count", signature, doc)
        errors = client.edit("Open", source, 1, uri)
        require(not errors, errors)
        for row, field, signature, doc in (
            (1, "reading", "readonly Meter<T>.reading T", "The measured value."),
            (2, "detail", "pkg readonly Meter<T>.detail uint", "Shared by this package."),
            (3, "low", "Meter<T>.low uint", "Documents only the first field."),
            (3, "high", "Meter<T>.high uint", None),
            (4, "value", "_Result.value uint", None),
            (5, "reading", "readonly Meter<T>.reading T", "The measured value."),
        ):
            _member_hover(client, uri, source, row, field, field, signature, doc)
        members = (
            ((6, 11), 11, "Pick", "Selection<T>.Pick(value T)", "Choose a value."),
            ((7, 12), 11, "Empty", "Selection<T>.Empty", None),
            ((8,), 14, "read", "Reader.read(x uint) uint uses io", "Read one value."),
        )
        for rows, _, name, signature, doc in members:
            for row in rows:
                _member_hover(client, uri, source, row, name, name, signature, doc)
        manifest = records.parent / "qq.toml"
        manifest.write_text('name="nested"\nsrc="."\n', encoding="utf-8")
        diagnostic, = client.edit("Save", v=1, uri=uri)
        require(diagnostic["code"] == "E113", diagnostic)
        _member_hover(client, uri, source, 2, "m.detail", "detail")
        _member_hover(client, uri, source, 4, ".value", "value", "_Result.value uint")
        errors = client.edit("Open", peer, 1, records.as_uri())
        require(not errors, errors)
        for _, declaration, name, signature, doc in members:
            _member_hover(client, records.as_uri(), peer, declaration, name, name, signature, doc)


def check(qq, root):
    if not __debug__:
        raise SystemExit("LSP tests require Python assertions")
    texts = {
        "leaf": LEAF,
        "left": f"pub import leaf: {SYMBOLS}\n",
        "right": f'pub import "./leaf.qq": {SYMBOLS}\n',
        "facade": f"pub import left: {SYMBOLS}\npub import right: {SYMBOLS}\ndirect() uint: 7\n",
        "other": "count(input uint) uint: input\n",
        "main": MAIN,
    }
    files = {}
    for name, text in texts.items():
        p = root / (name + ".qq")
        p.write_text(text)
        files[name] = p.as_uri()
    with server(qq, root, rootUri=root.as_uri(), capabilities=RENAME_CAPABILITIES) as client:
        assert not client.edit("Open", MAIN, 1, files["main"])
        navigation(client, texts, files, files["main"])
        completions(client, files["main"])
        partial(client, files["main"], files["leaf"])
        reflected_properties(client, root, files["leaf"])
    field_hover(qq, root / "fields")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-lsp-exports-") as tmp:
        check(args.qq.resolve(), Path(tmp))
    print("Editor lookups agree with checked public imports")


if __name__ == "__main__":
    main()
