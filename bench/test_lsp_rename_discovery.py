#!/usr/bin/env python3
"""Check workspace traversal boundaries for LSP discovery."""

import argparse
import os
import tempfile
from pathlib import Path
from unittest.mock import patch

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


def check_folder_scope(qq, project):
    source = project / "src"
    selected = source / "inner"
    selected.mkdir(parents=True)
    (project / "qq.toml").write_text('name="example"\nentry="src/main.qq"\n', encoding="utf-8")
    declaration = "lookup() uint: 4\n"
    caller = "import inner/helper\nread() uint: helper.lookup()\n"
    entry = caller.replace("read()", "main()")
    texts = {selected / "helper.qq": declaration, selected / "caller.qq": caller, source / "main.qq": entry}
    for path, text in texts.items():
        path.write_text(text, encoding="utf-8")
    target, peer, outside = (p.as_uri() for p in texts)
    folder = {"name": selected.name, "uri": selected.as_uri()}
    base = {"capabilities": RENAME_CAPABILITIES, "rootUri": selected.as_uri()}

    def check_scope(client, expected, references=None):
        locations = expected if references is None else references
        refs = _references(client, target)
        hits = refs.get("result")
        require(isinstance(hits, list) and sorted(hit["uri"] for hit in hits) == sorted(locations), refs)
        reply = _rename(client, declaration, "lookup", "fresh", target)
        sources = {target: declaration, **expected}
        versions = dict.fromkeys(sources)
        versions[target] = 7
        changed = _apply_rename_plan(reply, sources, versions)
        require(changed == {uri: text.replace("lookup", "fresh") for uri, text in sources.items()}, reply)

    for options, expected in (
        ({"workspaceFolders": [folder]}, {peer: caller}),
        ({}, {peer: caller}),
        ({"workspaceFolders": []}, {}),
    ):
        with _rename_session(qq, project / "cache", {**base, **options}, b"", cwd=project) as client:
            require(not client.edit("Open", declaration, 7, target), target)
            check_scope(client, expected)
            require(not client.edit("Open", entry, 11, outside), outside)
            refs = _references(client, target)
            require(sorted(hit["uri"] for hit in refs["result"]) == sorted(expected), refs)
            reply = _rename(client, declaration, "lookup", "fresh", target)
            require(reply.get("error", {}).get("code") == -32803, reply)
            client.send("textDocument/didClose", {"textDocument": {"uri": outside}})
            if options.get("workspaceFolders") == []:
                require(not client.edit("Open", caller, 9, peer), peer)
                origin = {"textDocument": {"uri": peer}, "position": {"line": 1, "character": 21}}
                require(client.call("textDocument/prepareRename", origin) is None, origin)
                reply = _rename(client, caller, "lookup", "fresh", peer)
                require(reply.get("error", {}).get("code") == -32803, reply)

    with _rename_session(qq, project / "cache", {"capabilities": RENAME_CAPABILITIES}, b"", cwd=project) as client:
        require(not client.edit("Open", declaration, 7, target), target)
        check_scope(client, {peer: caller, outside: entry}, [outside])
    require(all(p.read_bytes() == text.encode() for p, text in texts.items()), "rename wrote source files")


def check_sdk_callers(qq, project):
    sdk = project / "std"
    folder = project / "app"
    sdk.mkdir(parents=True)
    folder.mkdir()
    source = "lookup() uint: 4\nother() uint: 7\n"
    caller = "import std/helper\nread() uint: helper.lookup()\n"
    idle = caller.replace("lookup", "other")
    target = sdk / "helper.qq"
    target.write_text(source, encoding="utf-8")
    paths = [folder / "user.qq", project / "outside.qq", folder / "closed.qq"]
    for path in paths:
        path.write_text(caller, encoding="utf-8")
    uri = target.as_uri()
    inside, outside, _ = (p.as_uri() for p in paths)
    root = folder.as_uri()
    selected = {"name": folder.name, "uri": root}
    col = caller.splitlines()[1].index("lookup")
    for settings, visible in (
        ({"workspaceFolders": [selected], "rootUri": project.as_uri()}, [inside]),
        ({"rootUri": root}, [inside]),
        ({"workspaceFolders": [], "rootUri": root}, []),
        ({}, [inside, outside]),
    ):
        params = {"capabilities": RENAME_CAPABILITIES, **settings}
        with patch("lsp_harness.ROOT", project), _rename_session(
            qq, project / "cache", params, b"", cwd=folder,
        ) as client:
            for version, path in enumerate((inside, outside), 8):
                require(not client.edit("Open", caller, version, path), path)
            require(not client.edit("Open", source, 7, uri), uri)
            hits = _references(client, uri)
            expected = [{"uri": path, "range": span(1, col, col + len("lookup"))} for path in sorted(visible)]
            require(sorted(hits["result"], key=lambda hit: hit["uri"]) == expected, hits)
            # An SDK import reads the original file even during speculative validation.
            shifted = "// draft\n" + source
            require(not client.edit("Change", shifted, 8, uri), uri)
            reply = _rename(client, shifted, "lookup", "fresh", uri)
            require("result" not in reply and reply.get("error", {}).get("code") == -32803, reply)
            require(not client.edit("Change", source, 9, uri), uri)
            for path in (inside, outside):
                reply = _rename(client, source, "lookup", "fresh", uri)
                require("result" not in reply and reply.get("error", {}).get("code") == -32803, reply)
                require(not client.edit("Change", idle, 10, path), path)
            reply = _rename(client, source, "lookup", "fresh", uri)
            changed = _apply_rename_plan(reply, {uri: source}, {uri: 9})
            require(changed == {uri: source.replace("lookup", "fresh")}, reply)
    require(target.read_bytes() == source.encode() and all(p.read_bytes() == caller.encode() for p in paths), paths)


def check_linked_roots(qq, temp):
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
    ancestor = linked / "project"
    direct = temp / "linked-project"
    direct.symlink_to(project, target_is_directory=True)
    for root, folders, root_uri in (
        (ancestor, [ancestor], None),
        (ancestor, [ancestor, project], None),
        (ancestor, [], None),
        (direct, [], direct),
        (direct, [direct, project], None),
    ):
        h, closed, opened = ((root / "src" / name).as_uri() for name in files)
        sources = {h: declaration, closed: caller, opened: overlay}
        expected = {uri: text.replace("lookup", "replacement") for uri, text in sources.items()}
        params = {"capabilities": RENAME_CAPABILITIES}
        if folders:
            params["workspaceFolders"] = [{"uri": folder.as_uri(), "name": folder.parent.name} for folder in folders]
        if root_uri:
            params["rootUri"] = root_uri.as_uri()
        with _rename_session(qq, temp / "cache", params, b"", cwd=project) as client:
            require(not client.edit("Open", declaration, 7, h), "linked declaration must open cleanly")
            require(not client.edit("Open", overlay, 9, opened), "linked overlay must open cleanly")
            if folders or root_uri:
                reply = _references(client, h)
                require("result" in reply, (root, reply))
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

            if folders == [root] or root_uri:
                overflow = source / "large.qq"
                overflow.write_bytes(large.read_bytes())
                reply = _rename(client, declaration, "lookup", "replacement", h)
                label = root / "src/large.qq"
                require(reply.get("error") == {
                    "code": -32803,
                    "message": f"source exceeds the 1 MiB file limit ({label.as_posix()})",
                }, reply)
                overflow.unlink()

    check_mixed_roots(qq, temp / "cache", project, direct, declaration)
    check_open_aliases(qq, temp / "cache", project, direct, declaration, caller)
    require(all((source / name).read_bytes() == text.encode() for name, text in files.items()),
            "workspace requests changed source files")


def check_mixed_roots(qq, cache, project, linked, declaration):
    overlay = (
        "import helper\nimport nested/closed\n"
        'linked_open() uint: "😀".len+helper.lookup()+helper.lookup()+closed.linked_closed()\n'
    )
    params = {
        "capabilities": RENAME_CAPABILITIES,
        "workspaceFolders": [{"uri": root.as_uri(), "name": root.name} for root in (linked, project)],
    }

    def change_uri(change):
        return change["textDocument"]["uri"]

    for declaration_root, caller_root in ((project, linked), (linked, project)):
        h = (declaration_root / "src/helper.qq").as_uri()
        opened = (caller_root / "src/opened.qq").as_uri()
        closed = (declaration_root / "src/nested/closed.qq").as_uri()
        # Both calls follow a character that occupies two UTF-16 units.
        ranges = {h: [span(0, 0, 6)], opened: [span(2, 36, 42), span(2, 52, 58)], closed: [span(1, 29, 35)]}
        want_refs = [(uri, hit) for uri in (opened, closed) for hit in ranges[uri]]
        want_changes = [
            {"textDocument": {"uri": uri, "version": version},
             "edits": [{"range": hit, "newText": "replacement"} for hit in reversed(ranges[uri])]}
            for uri, version in ((h, 7), (opened, 9), (closed, None))
        ]
        docs = ((declaration, 7, h), (overlay, 9, opened))
        for order in (docs, docs[::-1]):
            case = (declaration_root.name, caller_root.name, order[0][1])
            with _rename_session(qq, cache, params, b"", cwd=project) as client:
                for text, version, uri in order:
                    require(not client.edit("Open", text, version, uri), (case, uri))

                refs = _references(client, h)
                require("result" in refs, (case, refs))
                hits = [(hit["uri"], hit["range"]) for hit in refs["result"]]
                require(len(hits) == len(want_refs) and all(hit in hits for hit in want_refs), (case, refs))

                rename = _rename(client, declaration, "lookup", "replacement", h)
                require("result" in rename, (case, rename))
                changes = rename["result"]["documentChanges"]
                require(sorted(changes, key=change_uri) == sorted(want_changes, key=change_uri), (case, rename))

                symbols = client.call("workspace/symbol", {"query": "linked_"})
                names = sorted((hit["name"], hit["location"]["uri"]) for hit in symbols)
                require(names == [("linked_closed", closed), ("linked_open", opened)], (case, names))
                definition = client.definition(2, 36, uri=opened)
                require(definition == {"uri": h, "range": ranges[h][0]}, (case, definition))


def check_open_aliases(qq, cache, project, linked, declaration, caller):
    params = {"capabilities": RENAME_CAPABILITIES}
    real, alias = ((root / "src/helper.qq").as_uri() for root in (project, linked))
    closed = {uri: (root / "src/nested/closed.qq").as_uri() for uri, root in ((real, project), (alias, linked))}
    for uris in ((real, alias), (alias, real)):
        with _rename_session(qq, cache, params, b"", cwd=project) as client:
            versions = dict(zip(uris, (7, 9)))
            for uri, version in versions.items():
                require(not client.edit("Open", declaration, version, uri), uri)
            for uri, version in versions.items():
                reply = _rename(client, declaration, "lookup", "replacement", uri)
                sources = {uri: declaration, closed[uri]: caller}
                expected = {path: text.replace("lookup", "replacement") for path, text in sources.items()}
                require(_apply_rename_plan(reply, sources, {uri: version, closed[uri]: None}) == expected, reply)
            changed = "\n" + declaration.replace(": 2", ": 3")
            require(not client.edit("Change", changed, 10, alias), alias)
            for uri, text in ((real, declaration), (alias, changed)):
                reply = _rename(client, text, "lookup", "replacement", uri)
                require(reply.get("error") == {
                    "code": -32803, "message": "conflicting open snapshots refer to the same file",
                }, reply)


def check_alias_callers(qq, cache, project, linked, declaration):
    target = (linked / "src/helper.qq").as_uri()
    caller_path = project / "src/caller.qq"
    alias = linked / "src/caller.qq"
    calling = "import helper\nread() uint: helper.lookup()\n"
    idle = "import helper\nread() uint: 1\n"
    caller_path.write_text(idle, encoding="utf-8")
    params = {"capabilities": RENAME_CAPABILITIES, "rootUri": (linked / "src").as_uri()}
    for physical_text, linked_text in ((calling, calling), (idle, calling), (calling, idle)):
        docs = ((caller_path.as_uri(), 19, physical_text), (alias.as_uri(), 27, linked_text))
        versions = {uri: version for uri, version, _ in docs}
        for order in (docs, docs[::-1]):
            case = (physical_text, linked_text, order[0][0])
            with _rename_session(qq, cache, params, b"", cwd=project) as client:
                require(not client.edit("Open", declaration, 7, target), target)
                for uri, version, text in order:
                    require(not client.edit("Open", text, version, uri), (case, uri))
                reply = _rename(client, declaration, "lookup", "replacement", target)
                if physical_text != linked_text:
                    require("result" not in reply and reply.get("error") == {
                        "code": -32803, "message": "conflicting open snapshots refer to the same file",
                    }, (case, reply))
                    continue
                require("result" in reply, (case, reply))
                changes = reply["result"]["documentChanges"]
                targets = {change["textDocument"]["uri"] for change in changes}
                require(len(changes) == 2 and len(targets) == 2 and target in targets, (case, reply))
                selected, = targets - {target}
                require(selected in versions, (case, reply))
                sources = {target: declaration, selected: calling}
                expected = {uri: text.replace("lookup", "replacement") for uri, text in sources.items()}
                require(_apply_rename_plan(reply, sources, {target: 7, selected: versions[selected]}) == expected,
                        (case, reply))
    require(caller_path.read_bytes() == idle.encode(), "rename modified the caller on disk")


def check_alias_relevance(qq, cache, project, linked, declaration):
    source = project / "src"
    target, caller = ((source / name).as_uri() for name in ("helper.qq", "uses_helper.qq"))
    call = "import helper\nuse_it() uint: helper.lookup()\n"
    (source / "uses_helper.qq").write_text(call, encoding="utf-8")
    files = {target: declaration, caller: call}
    expected = {uri: text.replace("lookup", "replacement") for uri, text in files.items()}
    params = {"capabilities": RENAME_CAPABILITIES, "rootUri": source.as_uri()}
    idle = "unrelated() uint: 7\n"
    conflict = {"code": -32803, "message": "conflicting open snapshots refer to the same file"}

    for folder, module in ((source, "helper"), (project, "src/helper")):
        path = folder / "spare.qq"
        path.write_text(idle, encoding="utf-8")
        physical, alias = path.as_uri(), (linked / path.relative_to(project)).as_uri()
        for order in ((physical, alias), (alias, physical)):
            with _rename_session(qq, cache, params, b"", cwd=project) as client:
                require(not client.edit("Open", declaration, 7, target), target)
                for uri in order:
                    require(not client.edit("Open", idle, 9, uri), (folder, order, uri))

                def safe_rename():
                    reply = _rename(client, declaration, "lookup", "replacement", target)
                    require(_apply_rename_plan(reply, files, {target: 7, caller: None}) == expected, (order, reply))

                safe_rename()
                for version, text in ((10, idle.replace("7", "9")), (11, "lookup() uint: 9\n")):
                    require(not client.edit("Change", text, version, alias), (folder, order, text))
                    safe_rename()
                # A real import matters even when this version has no token to edit.
                text = f"import {module}\n" + idle
                require(not client.edit("Change", text, 12, alias), (folder, order, text))
                reply = _rename(client, declaration, "lookup", "replacement", target)
                require(reply.get("error") == conflict, (folder, order, reply))
                client.send("textDocument/didClose", {"textDocument": {"uri": alias}})
                safe_rename()
        require(path.read_bytes() == idle.encode(), "rename modified the unrelated file on disk")


def check_outside_dependent(qq, cache, project, linked, declaration):
    sibling = "replacement() uint: 3\n"
    dependent = "import src/helper.*\nimport other.*\nread() uint: replacement()\n"
    (project / "other.qq").write_text(sibling, encoding="utf-8")
    path = project / "outside.qq"
    path.write_text(dependent, encoding="utf-8")
    uri = path.as_uri()
    for root in (project, linked):
        target = (root / "src/helper.qq").as_uri()
        params = {"capabilities": RENAME_CAPABILITIES, "rootUri": (root / "src").as_uri()}
        with _rename_session(qq, cache, params, b"", cwd=project) as client:
            require(not client.edit("Open", declaration, 7, target), target)
            require(not client.edit("Open", dependent, 19, uri), uri)
            safe = _rename(client, declaration, "lookup", "available", target)
            require(_apply_rename_plan(safe, {target: declaration}, {target: 7}) == {
                target: declaration.replace("lookup", "available"),
            }, safe)
            reply = _rename(client, declaration, "lookup", "replacement", target)
            require("result" not in reply and reply.get("error") == {
                "code": -32803, "message": "an affected document does not typecheck after rename",
            }, (target, reply))
            # Applying the declaration edit alone makes the wildcard imports ambiguous.
            changed = declaration.replace("lookup", "replacement")
            require(not client.edit("Change", changed, 8, target), target)
            diagnostics = client.edit("Change", dependent, 20, uri)
            require([item["code"] for item in diagnostics] == ["E118"], diagnostics)
    require(path.read_bytes() == dependent.encode(), "rename modified the dependent on disk")


def check_alias_rename(qq, temp):
    if os.name == "nt":
        return
    project = temp / "physical"
    source = project / "src"
    source.mkdir(parents=True)
    linked = temp / "linked"
    linked.symlink_to(project, target_is_directory=True)
    declaration = "lookup() uint: 2\n"
    helper = source / "helper.qq"
    helper.write_text(declaration, encoding="utf-8")
    check_alias_callers(qq, temp / "cache", project, linked, declaration)
    check_outside_dependent(qq, temp / "cache", project, linked, declaration)
    check_alias_relevance(qq, temp / "cache", project, linked, declaration)
    require(helper.read_bytes() == declaration.encode(), "rename modified the declaration on disk")


def check_rootless_linked_roots(qq, temp):
    if os.name == "nt":
        return
    physical = temp / "physical"
    physical.mkdir(parents=True)
    linked = temp / "linked"
    linked.symlink_to(physical, target_is_directory=True)
    sources = {
        "helper.qq": "lookup() uint: 2\n",
        "closed.qq": "import helper\nread() uint: helper.lookup()\n",
        # The open helper is available as an overlay. Resolve the other import from disk.
        "main.qq": "import closed\nimport helper\nmain() uint: closed.read()+helper.lookup()\n",
    }
    for name, text in sources.items():
        (physical / name).write_text(text, encoding="utf-8")
    for directory, empty in ((physical, False), (linked, False), (linked, True)):
        params = {"capabilities": RENAME_CAPABILITIES}
        if empty:
            params["workspaceFolders"] = []
        files = {(directory / name).as_uri(): text for name, text in sources.items()}
        target = (directory / "helper.qq").as_uri()
        if empty:
            files = {target: files[target]}
        versions = dict.fromkeys(files)
        versions[target] = 7
        expected = {uri: text.replace("lookup", "replacement") for uri, text in files.items()}
        with _rename_session(qq, temp / "cache", params, b"", cwd=physical) as client:
            require(not client.edit("Open", files[target], 7, target), target)
            reply = _rename(client, files[target], "lookup", "replacement", target)
            require(_apply_rename_plan(reply, files, versions) == expected, (target, empty, reply))
    require(all((physical / name).read_bytes() == text.encode() for name, text in sources.items()),
            "rename modified source files on disk")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq_lsp_rename_discovery_") as temp:
        root = Path(temp).resolve()
        check(qq, root / "cache")
        check_folder_scope(qq, root / "folders")
        check_sdk_callers(qq, root / "sdk")
        check_linked_roots(qq, root)
        check_alias_rename(qq, root / "aliases")
        check_rootless_linked_roots(qq, root / "rootless")
    print("LSP discovery keeps callers and client paths within the selected workspace")


if __name__ == "__main__":
    main()
