#!/usr/bin/env python3
"""Check workspace traversal boundaries for LSP discovery."""

import argparse
import os
import tempfile
from pathlib import Path

from lsp_harness import (
    RENAME_CAPABILITIES, ROOT, _apply_rename_plan, _rename, _rename_session, _rename_workspace, require, span,
)


def check(qq, cache):
    declaration = "lookup() uint: 2\n"
    caller = "import helper\nf() uint: helper.lookup()\n"
    files = {
        "qq.toml": 'name="example"\nentry="src/helper.qq"\n',
        "src/helper.qq": declaration,
        "src/closed.qq": caller,
        "target/generated.qq": caller,
        "nested/.git-tools/ordinary.qq": caller,
        ".git/snapshot.qq": caller,
        f"nested/{'.Git' if os.name == 'nt' else '.git'}/snapshot.qq": caller,
    }
    with _rename_workspace(qq, cache, files) as (root, client):
        uri = (root / "src/helper.qq").as_uri()
        require(not client.edit("Open", declaration, 7, uri), "declaration must open cleanly")
        sources = {(root / name).as_uri(): files[name] for name in (
            "src/helper.qq", "src/closed.qq", "target/generated.qq", "nested/.git-tools/ordinary.qq",
        )}
        versions = {path: None for path in sources}
        versions[uri] = 7
        expected = {path: src.replace("lookup", "replacement") for path, src in sources.items()}
        for extra_git_file in (False, True):
            if extra_git_file:
                (root / ".git/large.qq").write_bytes(b"//" + b"x" * (1 << 20))
            reply = _rename(client, declaration, "lookup", "replacement", uri)
            changed = _apply_rename_plan(reply, sources, versions)
            require(changed == expected, changed)


def _references(client, uri):
    return client.request_raw("textDocument/references", {
        "textDocument": {"uri": uri},
        "position": {"line": 0, "character": 0},
        "context": {"includeDeclaration": False},
    })


def check_linked_parent(qq, temp):
    # POSIX directory enumeration refuses links in each path component.
    if os.name == "nt":
        return
    project = temp / "physical" / "project"
    source = project / "src"
    (source / "nested").mkdir(parents=True)
    (project / "qq.toml").write_text('entry="src/helper.qq"\n', encoding="utf-8")
    declaration = "lookup() uint: 2\n"
    caller = "import helper\nlinked_closed() uint: helper.lookup()\n"
    overlay = caller.replace("linked_closed", "linked_open")
    files = {"helper.qq": declaration, "nested/closed.qq": caller, "opened.qq": "linked_disk() uint: 1\n"}
    for name, text in files.items():
        (source / name).write_text(text, encoding="utf-8")

    outside = temp / "outside"
    outside.mkdir()
    large = outside / "large.qq"
    large.write_bytes(b"//" + b"x" * (1 << 20))
    (source / "linked_dir").symlink_to(outside, target_is_directory=True)
    (source / "linked_file.qq").symlink_to(large)
    linked = temp / "linked"
    linked.symlink_to(project.parent, target_is_directory=True)
    root = linked / "project"
    h, closed, opened = ((root / "src" / name).as_uri() for name in files)
    sources = {h: declaration, closed: caller, opened: overlay}
    expected = {uri: text.replace("lookup", "replacement") for uri, text in sources.items()}

    for folders in ([root], [root, project], []):
        params = {"capabilities": RENAME_CAPABILITIES}
        if folders:
            params["workspaceFolders"] = [{"uri": folder.as_uri(), "name": folder.parent.name} for folder in folders]
        with _rename_session(qq, temp / "cache", params, b"", cwd=project) as client:
            require(not client.edit("Open", declaration, 7, h), "linked declaration must open cleanly")
            require(not client.edit("Open", overlay, 9, opened), "linked overlay must open cleanly")
            if folders:
                reply = _references(client, h)
                require("result" in reply, reply)
                want = {}
                for uri in (closed, opened):
                    col = sources[uri].splitlines()[1].index("lookup")
                    want[uri] = span(1, col, col + len("lookup"))
                hits = reply["result"]
                require(len(hits) == len(want) and {hit["uri"]: hit["range"] for hit in hits} == want, hits)
            rename = _rename(client, declaration, "lookup", "replacement", h)
            changed = _apply_rename_plan(rename, sources, {h: 7, closed: None, opened: 9})
            require(changed == expected, changed)
            reply = client.request_raw("workspace/symbol", {"query": "linked_"})
            require("result" in reply, reply)
            symbols = sorted((hit["name"], hit["location"]["uri"]) for hit in reply["result"])
            require(symbols == [("linked_closed", closed), ("linked_open", opened)], symbols)

            if folders == [root]:
                overflow = source / "large.qq"
                overflow.write_bytes(large.read_bytes())
                reply = _rename(client, declaration, "lookup", "replacement", h)
                label = root / "src/large.qq"
                require(reply.get("error") == {
                    "code": -32803,
                    "message": f"source exceeds the 1 MiB file limit ({label.as_posix()})",
                }, reply)
                overflow.unlink()

    direct = temp / "linked-project"
    direct.symlink_to(project, target_is_directory=True)
    direct_uri = (direct / "src/helper.qq").as_uri()
    params = {"capabilities": RENAME_CAPABILITIES, "rootUri": direct.as_uri()}
    with _rename_session(qq, temp / "cache", params, b"", cwd=project) as client:
        require(not client.edit("Open", declaration, 7, direct_uri), "direct link control must open cleanly")
        reply = _references(client, direct_uri)
        require(reply.get("error", {}).get("code") == -32803, reply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq_lsp_rename_discovery_") as temp:
        root = Path(temp).resolve()
        check(qq, root / "cache")
        check_linked_parent(qq, root)
    print("LSP discovery keeps callers and client paths within the selected workspace")


if __name__ == "__main__":
    main()
