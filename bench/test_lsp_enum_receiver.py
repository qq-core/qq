#!/usr/bin/env python3
"""Check navigation through explicitly specialized enum receivers."""
import argparse
import tempfile
from pathlib import Path

if __package__:
    from .lsp_harness import ROOT, _apply_rename_plan, _rename, _rename_workspace, require, span
else:
    from lsp_harness import ROOT, _apply_rename_plan, _rename, _rename_workspace, require, span


ENUM = "enum Tag<T>: One(T), Two\n"


def equal(actual, expected, subject):
    require(actual == expected, (subject, actual, expected))


def edit(client, kind, uri, text="", version=None):
    equal(client.edit(kind, text, version, uri), [], (kind, uri))


def site(root, files, name, row, token="One"):
    col = files[name].splitlines()[row].index(token)
    return {"uri": (root / name).as_uri(), "range": span(row, col, col + len(token))}


def references(client, hit):
    params = {"textDocument": {"uri": hit["uri"]}, "position": hit["range"]["start"],
              "context": {"includeDeclaration": False}}
    return client.call("textDocument/references", params)


def definition(client, hit):
    start = hit["range"]["start"]
    return client.definition(start["line"], start["character"], hit["uri"])


def prepare(client, hit):
    return client.call("textDocument/prepareRename", {
        "textDocument": {"uri": hit["uri"]}, "position": hit["range"]["start"],
    })


def check_checked(qq, cache):
    files = {
        "model.qq": ENUM,
        "use.qq": "import model as real\nread() real.Tag<uint>: real.Tag<uint>.One(1)\n",
    }
    with _rename_workspace(qq, cache, files) as (root, client):
        decl = site(root, files, "model.qq", 0)
        use = site(root, files, "use.qq", 1)
        du, uu = decl["uri"], use["uri"]
        edit(client, "Open", du, files["model.qq"], 1)
        equal(references(client, decl), [use], "checked references")
        edit(client, "Open", uu, files["use.qq"], 2)
        equal(definition(client, use), decl, "checked definition")
        equal(prepare(client, use), {"range": use["range"], "placeholder": "One"}, "checked prepareRename")
        plan = _rename(client, files["use.qq"], "One", "First", uu)
        texts = {du: files["model.qq"], uu: files["use.qq"]}
        renamed = {uri: text.replace("One", "First") for uri, text in texts.items()}
        equal(_apply_rename_plan(plan, texts, {du: 1, uu: 2}), renamed, "checked rename")


def check_unrelated(qq, cache):
    files = {
        "model.qq": ENUM,
        "other.qq": ENUM,
        "shadowed.qq": (
            "import model.*\nimport model as real\n"
            "named<T>(Tag T) uint: Tag<T>.One(1)\n"
            "qualified<T>(real T) uint: real.Tag<T>.One(1)\n"
            "wrong_arity<T>(x T) uint: real.Tag<T,uint>.One(x)\n"
        ),
        "ambiguous.qq": "import model.*\nimport other.*\nread<T>(x T) uint: Tag<T>.One(x)\n",
    }
    with _rename_workspace(qq, cache, files) as (root, client):
        decl = site(root, files, "model.qq", 0)
        edit(client, "Open", decl["uri"], ENUM, 1)
        equal(references(client, decl), [], "unrelated references")
        for version, (name, rows) in enumerate((("ambiguous.qq", (2,)), ("shadowed.qq", (2, 3, 4))), 2):
            uri = (root / name).as_uri()
            edit(client, "Open", uri, files[name], version)
            for row in rows:
                hit = definition(client, site(root, files, name, row))
                equal(hit, None, ("unrelated definition", name, row))


def check_uninstantiated(qq, cache):
    def template(name):
        return f"read<T>(x T) {name}<T>: {name}<T>.One(x)\nempty<T>() {name}<T>: {name}<T>.Two\n"

    files = {
        "model.qq": ENUM + template("Tag"),
        "hop.qq": "pub import model: Tag\n",
        "bridge.qq": "pub import hop: Tag\n",
        "qualified.qq": "import model as real\n" + template("real.Tag"),
        "reexport.qq": "import bridge as real\n" + template("real.Tag"),
        "wildcard.qq": "import bridge.*\n" + template("Tag"),
    }
    with _rename_workspace(qq, cache, files) as (root, client):
        names = ("model.qq", "qualified.qq", "reexport.qq", "wildcard.qq")
        uri = (root / "model.qq").as_uri()
        edit(client, "Open", uri, files["model.qq"], 1)
        for row, token in enumerate(("One", "Two"), 1):
            decl = site(root, files, "model.qq", 0, token)
            uses = [site(root, files, name, row, token) for name in names]
            actual = references(client, decl)
            equal(sorted(actual, key=lambda hit: hit["uri"]), uses, ("generic references", token))
            for version, (name, use) in enumerate(zip(names, uses), row * 10):
                if name != "model.qq":
                    edit(client, "Open", use["uri"], files[name], version)
                hit = definition(client, use)
                equal(hit, decl, ("generic definition", name, token))
                equal(prepare(client, use), None, ("generic use prepareRename", name, token))
                reply = _rename(client, files[name], token, "Replacement", use["uri"],
                                occurrence=int(name == "model.qq"))
                equal(reply.get("error", {}).get("code"), -32803, (name, token, reply))
                if name != "model.qq":
                    edit(client, "Close", use["uri"])
            target = {"range": decl["range"], "placeholder": token}
            equal(prepare(client, decl), target, ("generic declaration prepareRename", token))
            reply = _rename(client, files["model.qq"], token, "Replacement", uri)
            equal(reply.get("error", {}).get("code"), -32803, reply)


def check_long_receiver(qq, cache):
    # A long type name uses the allocated lookup key instead of the stack buffer.
    name = "Receiver" + "Segment" * 20
    files = {
        "model.qq": f"enum {name}<T>: One(T), Two\n",
        "bridge.qq": f"pub import model: {name}\n",
    }
    for path, statement, receiver in (
        ("qualified.qq", "import bridge as real", f"real.{name}"),
        ("wildcard.qq", "import bridge.*", name),
    ):
        files[path] = (f"{statement}\n"
                       f"read<T>(x T) {receiver}<T>: {receiver}<T>.One(x)\n"
                       f"empty<T>() {receiver}<T>: {receiver}<T>.Two\n")
    with _rename_workspace(qq, cache, files) as (root, client):
        for version, path in enumerate(("qualified.qq", "wildcard.qq"), 1):
            edit(client, "Open", (root / path).as_uri(), files[path], version)
            for row, token in enumerate(("One", "Two"), 1):
                use = site(root, files, path, row, token)
                target = site(root, files, "model.qq", 0, token)
                equal(definition(client, use), target, ("long receiver definition", path, token))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    qq = parser.parse_args().qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-lsp-enum-") as tmp:
        cache = Path(tmp) / "cache"
        check_checked(qq, cache)
        check_unrelated(qq, cache)
        check_uninstantiated(qq, cache)
        check_long_receiver(qq, cache)
    print("LSP specialized enum receiver checks passed")


if __name__ == "__main__":
    main()
