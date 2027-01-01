#!/usr/bin/env python3
"""Check save and file watcher synchronization against disk and editor overlays."""
import argparse
from contextlib import contextmanager
import errno
import json
import os
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .lsp_harness import Client, ROOT, require, span, stdio_process
else:
    from lsp_harness import Client, ROOT, require, span, stdio_process


def _expect(actual, expected):
    require(actual == expected, (actual, expected))


@contextmanager
def _server(qq, root, watch=None, folders=()):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CACHE=str(root / "cache"))
    with stdio_process([qq, "lsp"], cwd=root, env=settings) as proc:
        c = Client(proc)
        options = {"rootUri": root.as_uri(), "capabilities": {"textDocument": {
            "synchronization": {"didSave": True},
        }}}
        if folders:
            options["workspaceFolders"] = [{"name": d.name, "uri": d.as_uri()} for d in folders]
        if watch is not None:
            options["capabilities"]["workspace"] = {"didChangeWatchedFiles": {"dynamicRegistration": watch}}
        sync = c.call("initialize", options)["capabilities"]["textDocumentSync"]
        c.send("initialized", {})
        if watch:
            request = c.receive()
            require(request.get("method") == "client/registerCapability" and request.get("id") is not None, request)
            registration, = request["params"]["registrations"]
            require(registration["method"] == "workspace/didChangeWatchedFiles", registration)
            watchers = registration["registerOptions"]["watchers"]
            require(sorted(w["globPattern"] for w in watchers) == ["**/*.qq", "**/qq.lock", "**/qq.toml"], watchers)
            c.write(json.dumps({"jsonrpc": "2.0", "id": request["id"], "result": None}).encode())
        yield c, sync
        require(c.call("shutdown", None) is None, "shutdown")
        c.send("exit", None)


def _closed_import(qq):
    with TemporaryDirectory(prefix="qq-lsp-save-") as temp:
        root = Path(temp).resolve()
        helper = root / "helper.qq"
        main = root / "main.qq"
        uri = main.as_uri()
        peer = helper.as_uri()
        col = len("run() uint: helper.")
        decl = "increment(x uint) uint: x+1\n"
        comment = "// moved on disk\n"
        initial, moved = decl + comment, comment + decl
        helper.write_text(initial, encoding="utf-8")
        source = "import helper\nrun() uint: helper.increment(1)\n"
        main.write_text(source, encoding="utf-8")

        def target(line, uri=peer):
            return {"uri": uri, "range": span(line, 0, len("increment"))}

        with _server(qq, root) as (c, sync):
            _expect(c.edit("Open", source, 1, uri), [])
            _expect(c.definition(1, col, uri), target(0))
            line = "// edited in the editor\n"
            c.send("textDocument/didChange", {"textDocument": {"uri": uri, "version": 2},
                                               "contentChanges": [{"range": span(1, 0, 0), "text": line}]})
            _expect(c.receive(uri, 2)["params"]["diagnostics"], [])
            edited = source.replace("\n", "\n" + line, 1)
            main.write_text(edited, encoding="utf-8")

            # Exercise the same notification an ordinary client sends. Sending it
            # even on an older server isolates the stale snapshot from negotiation.
            _expect(c.edit("Save", v=2, uri=uri), [])
            _expect(c.definition(2, col, uri), target(0))
            stamp = helper.stat()
            helper.write_text(moved, encoding="utf-8")
            os.utime(helper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            _expect(c.edit("Save", v=2, uri=uri), [])
            actual = c.definition(2, col, uri)
            require(actual == target(1), actual)
            require(sync == {"openClose": True, "change": 2, "save": True}, sync)
            for _ in range(3):
                _expect(c.edit("Save", v=2, uri=uri), [])
                _expect(c.definition(2, col, uri), target(1))

            helper.write_text(moved.replace("increment", "different"), encoding="utf-8")
            diagnostic, = c.edit("Save", v=2, uri=uri)
            require("increment" in diagnostic["message"], diagnostic)
            actual = c.definition(2, col, uri)
            require(actual is None, actual)
            helper.write_text(moved, encoding="utf-8")
            _expect(c.edit("Save", v=2, uri=uri), [])
            _expect(c.definition(2, col, uri), target(1))

            overlay_uri = peer.replace("file://", "file://localhost", 1)
            _expect(c.edit("Open", "\n" + moved, 1, overlay_uri), [])
            _expect(c.receive(uri, 2)["params"]["diagnostics"], [])
            helper.write_text(initial, encoding="utf-8")
            _expect(c.edit("Save", v=2, uri=uri), [])
            _expect(c.definition(2, col, uri), target(2, overlay_uri))
            _expect(c.edit("Close", uri=overlay_uri), [])
            _expect(c.receive(uri, 2)["params"]["diagnostics"], [])
            _expect(c.edit("Save", "\n" + edited, 2, uri), [])
            _expect(c.definition(3, col, uri), target(0))


def _watch(c, unopened, *changes):
    c.send("workspace/didChangeWatchedFiles", {"changes": [
        {"uri": path.as_uri(), "type": kind} for path, kind in changes
    ]})
    # Count every publication before a request that needs no checked document.
    c.request += 1
    c.send("textDocument/documentSymbol", {"textDocument": {"uri": unopened.as_uri()}}, c.request)
    reports = []
    while True:
        msg = c._message()
        if msg.get("id") == c.request:
            require(msg["result"] == [], msg)
            return reports
        require(msg.get("method") == "textDocument/publishDiagnostics", msg)
        reports.append(msg["params"])


def _watched_changes(qq):
    with TemporaryDirectory(prefix="qq-lsp-watch-") as temp:
        root = Path(temp).resolve()
        main, sibling, helper = (root / name for name in ("main.qq", "sibling.qq", "helper.qq"))
        uri, other = main.as_uri(), sibling.as_uri()
        disk = b"run() uint: 0\n"
        overlay = "import helper\r\nrun() uint: helper.increment(1)\r\n"
        col = len("run() uint: helper.")
        decl, comment = b"increment(x uint) uint: x+1\n", b"// moved on disk\n"
        initial, moved = decl + comment, comment + decl
        for path in main, sibling:
            path.write_bytes(disk)
        helper.write_bytes(initial)

        def target(line):
            return {"uri": helper.as_uri(), "range": span(line, 0, len("increment"))}

        with _server(qq, root, watch=False) as (c, _):
            _expect(c.edit("Open", overlay, 3, uri), [])
            _expect(c.edit("Open", overlay, 8, other), [])
            _expect(c.edit("Change", "\r\n" + overlay, 4, uri), [])
            _expect(c.definition(2, col, uri), target(0))
            unrelated = root / "unrelated.qq"
            unrelated.write_bytes(disk)
            _expect(_watch(c, unrelated, (unrelated, 1)), [])

            stamp = helper.stat()
            helper.write_bytes(moved)
            os.utime(helper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            updated = helper.stat()
            require((updated.st_size, updated.st_mtime_ns) == (stamp.st_size, stamp.st_mtime_ns), updated)
            reports = _watch(c, unrelated, (helper, 2), (unrelated, 2), (helper, 2))
            actual = c.definition(2, col, uri)
            require(actual == target(1), actual)
            _expect(c.definition(1, col, other), target(1))
            expected = [{"uri": doc, "version": v, "diagnostics": []} for doc, v in ((uri, 4), (other, 8))]
            require(sorted(reports, key=lambda row: row["uri"]) == expected, reports)
            require(main.read_bytes() == sibling.read_bytes() == disk, "watch changed files on disk")

        with _server(qq, root, watch=True) as (c, _):
            _expect(c.edit("Open", overlay, 3, uri), [])
            _expect(c.definition(1, col, uri), target(1))


def _local_shadow(qq):
    with TemporaryDirectory(prefix="qq-lsp-shadow-") as temp:
        root = Path(temp).resolve()
        main = root / "main.qq"
        source = "import std/math\nrun() uint: math.abs_i(-1)\n"
        main.write_text(source, encoding="utf-8")
        uri, col = main.as_uri(), len("run() uint: math.")
        local = root / "std" / "math.qq"
        with _server(qq, root) as (c, _):
            _expect(c.edit("Open", source, 1, uri), [])
            sdk = c.definition(1, col, uri)
            require(sdk and sdk["uri"] == (ROOT / "std" / "math.qq").resolve().as_uri(), sdk)
            local.parent.mkdir()
            local.write_text("abs_i(x int) uint: 1\n", encoding="utf-8")
            _expect(c.edit("Save", v=1, uri=uri), [])
            actual = c.definition(1, col, uri)
            require(actual == {"uri": local.as_uri(), "range": span(0, 0, 5)}, actual)
            local.unlink()
            _expect(c.edit("Save", v=1, uri=uri), [])
            _expect(c.definition(1, col, uri), sdk)


def _project(qq, change_manifest, watched=False):
    with TemporaryDirectory(prefix="qq-lsp-project-") as temp:
        root = Path(temp).resolve()
        manifest, lock = root / "qq.toml", root / "qq.lock"
        main = root / "app" / "main.qq"
        left, right = root / "left" / "helper.qq", root / "next" / "helper.qq"
        for item in (main, left, right):
            item.parent.mkdir()
        source = "import helper\nrun() uint: helper.value()\n"
        main.write_text(source, encoding="utf-8")
        for item in (left, right):
            item.write_text("value() uint: 0\n", encoding="utf-8")
        manifest.write_text('name = "app"\nversion = "0.1.0"\nentry = "app/main.qq"\nsrc = "left"\n',
                            encoding="utf-8")
        lock.write_text("#[pkg]]\nname x\n", encoding="utf-8")
        uri, col = main.as_uri(), len("run() uint: helper.")
        with _server(qq, root) as (c, _):
            _expect(c.edit("Open", source, 1, uri), [])
            left_target = {"uri": left.as_uri(), "range": span(0, 0, 5)}
            _expect(c.definition(1, col, uri), left_target)
            path = manifest if change_manifest else lock

            def refresh():
                if not watched:
                    return c.edit("Save", v=1, uri=uri)
                report, = _watch(c, path, (path, 2))
                require(report["uri"] == uri and report["version"] == 1, report)
                return report["diagnostics"]

            initial = path.read_bytes()
            updated = initial.replace(b'"left"', b'"next"') if change_manifest else b"[" + initial[1:]
            stamp = path.stat()
            path.write_bytes(updated)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            diagnostics = refresh()
            if change_manifest:
                require(not diagnostics, diagnostics)
                actual = c.definition(1, col, uri)
                require(actual == {"uri": right.as_uri(), "range": span(0, 0, 5)}, actual)
            else:
                require([d["code"] for d in diagnostics] == ["E001"], diagnostics)
                require("lock_bad_line" in diagnostics[0]["message"], diagnostics)
            path.write_bytes(initial)
            _expect(refresh(), [])
            _expect(c.definition(1, col, uri), left_target)


def _directory_alias(link, target):
    try:
        link.symlink_to(target, target_is_directory=True)
    except NotImplementedError:
        pass
    except OSError as error:
        if (error.errno not in (errno.EACCES, errno.EPERM, errno.ENOSYS, errno.ENOTSUP)
                and getattr(error, "winerror", None) not in (1, 50, 1314)):
            raise
    else:
        return True
    print("Skipping LSP save directory alias check because directory symlinks are unavailable")
    return False


def _changed_binding(qq):
    with TemporaryDirectory(prefix="qq-lsp-save-binding-") as temp:
        root = Path(temp).resolve()
        left, right = root / "left/item.qq", root / "right/item.qq"
        for path, text in ((left, "value() uint: 1\n"), (right, 'value() str: "right"\n')):
            path.parent.mkdir()
            path.write_text(text, encoding="utf-8")
        alias = root / "alias"
        if not _directory_alias(alias, left.parent):
            return
        main = root / "main.qq"
        source = ("import left/item as left\nimport right/item as right\n"
                  "import alias/item as chosen\nrun() uint: chosen.value()\n")
        main.write_text(source, encoding="utf-8")
        uri = main.as_uri()
        col = len("run() uint: chosen.")
        with _server(qq, root) as (c, _):
            _expect(c.edit("Open", source, 1, uri), [])
            _expect(c.definition(3, col, uri), {"uri": left.as_uri(), "range": span(0, 0, 5)})
            # Both files are already loaded. Only the third import changes its binding.
            alias.unlink()
            alias.symlink_to(right.parent, target_is_directory=True)
            diagnostics = c.edit("Save", v=1, uri=uri)
            require([d["code"] for d in diagnostics] == ["E116"], diagnostics)
            _expect(c.definition(3, col, uri), {"uri": right.as_uri(), "range": span(0, 0, 5)})

        # Watch both the last hover binding and any new one seen after a reload.
        other, col = "untitled:buffer.qq", len("run() str: chosen.")
        for watched in (right, left):
            alias.unlink()
            alias.symlink_to(right.parent, target_is_directory=True)
            with _server(qq, root, True) as (c, _):
                _expect(c.edit("Open", "local() uint: 1\n", 1, other), [])
                _expect(c.edit("Open", "import alias/item as chosen\nrun() str: chosen.value()\n", 1, uri), [])
                require(c.hover(0, 1, other) and c.hover(1, col, uri), uri)
                alias.unlink()
                alias.symlink_to(left.parent, target_is_directory=True)
                c.definition(1, col, uri)
                if watched == left and "uint" not in (c.hover(1, col, uri) or ""):
                    continue
                report, = _watch(c, root / "unopened.qq", (watched, 2))
                _expect([d["code"] for d in report["diagnostics"]], ["E116"])


def _expect_republished_type_error(c, uri, active):
    # Drain notifications without requesting analysis of the document under test.
    c.call("textDocument/documentSymbol", {"textDocument": {"uri": active}})
    diagnostics = c.published[uri]["diagnostics"]
    require([d["code"] for d in diagnostics] == ["E116"], diagnostics)


def _missing_alias(qq):
    with TemporaryDirectory(prefix="qq-lsp-missing-alias-") as temp:
        root = Path(temp).resolve()
        real, link = root / "real", root / "link"
        real.mkdir()
        if not _directory_alias(link, real):
            return
        main, peer = link / "main.qq", real / "late_peer.qq"
        uri = main.as_uri()
        source = "import late_peer\nrun() uint: late_peer.num()\n"
        main.write_text(source, encoding="utf-8")
        decl = "num() uint: 7\n"
        with _server(qq, root) as (c, _):
            errors = c.edit("Open", source, 4, uri)
            require({d["code"] for d in errors} == {"E108"}, errors)
            unrelated = root / peer.name
            reports = _watch(c, unrelated, (unrelated, 1))
            require(not reports, reports)
            clean = {"uri": uri, "version": 4, "diagnostics": []}
            peer.write_text(decl, encoding="utf-8")
            reports = _watch(c, unrelated, (peer, 1))
            require(reports == [clean], reports)
            peer.unlink()
            reports = _watch(c, unrelated, (peer, 3))
            require(reports == [{**clean, "diagnostics": errors}], reports)
            opened = c.edit("Open", decl, 1, peer.as_uri())
            require(not opened, opened)
            report = c.receive(uri, 4)["params"]
            require(report == clean, report)
            target = c.definition(1, len("run() uint: late_peer."), uri)
            require(target == {"uri": peer.as_uri(), "range": span(0, 0, 3)}, target)


def _newly_missing_peer(qq):
    with TemporaryDirectory(prefix="qq-lsp-save-peer-") as temp:
        root = Path(temp).resolve()
        main, helper = root / "app/main.qq", root / "helpers/item.qq"
        for path in (main, helper):
            path.parent.mkdir()
        (root / "src").mkdir()
        (root / "qq.toml").write_text('name="app"\nentry="app/main.qq"\nsrc="src"\n', encoding="utf-8")
        helper.write_text("value() uint: 1\n", encoding="utf-8")
        source = ("import helpers/item as anchor\nimport alias/item as shadow\n"
                  "anchor_value() uint: anchor.value()\nrun() uint: shadow.value()\n")
        main.write_text(source, encoding="utf-8")
        alias = main.parent / "alias"
        if (not _directory_alias(root / "alias", helper.parent)
                or not _directory_alias(alias, helper.parent)):
            return
        peer = (alias / "item.qq").as_uri()
        uri = main.as_uri()
        col = len("run() uint: shadow.")
        target = {"uri": helper.as_uri(), "range": span(0, 0, 5)}
        with _server(qq, root) as (c, _):
            _expect(c.edit("Open", source, 1, uri), [])
            _expect(c.definition(3, col, uri), target)
            # The second alias now misses. The fallback still binds the same module.
            alias.unlink()
            alias.mkdir()
            _expect(c.edit("Save", v=1, uri=uri), [])
            _expect(c.definition(3, col, uri), target)
            _expect(c.edit("Open", 'value() str: "overlay"\n', 1, peer), [])
            _expect_republished_type_error(c, uri, peer)
            _expect(c.definition(3, col, uri), {"uri": peer, "range": span(0, 0, 5)})


def _save_refreshes_dependents(qq):
    with TemporaryDirectory(prefix="qq-lsp-save-dependent-") as temp:
        root = Path(temp).resolve()
        main, helper, common = (root / name for name in ("main.qq", "helper.qq", "common.qq"))
        source = ("import helper\nimport common\n"
                  "first() uint: helper.value()\nsecond() uint: common.value()\n")
        helper_text = "value() uint: 1\n"
        for path, text in ((main, source), (helper, helper_text), (common, helper_text)):
            path.write_text(text, encoding="utf-8")
        uri, peer = main.as_uri(), helper.as_uri()
        with _server(qq, root) as (c, _):
            _expect(c.edit("Open", helper_text, 1, peer), [])
            _expect(c.edit("Open", source, 1, uri), [])
            # Park the checked snapshot and diagnostics on the unchanged helper.
            _expect(c.edit("Change", helper_text, 2, peer), [])
            common.write_text('value() str: "changed"\n', encoding="utf-8")
            _expect(c.edit("Save", v=2, uri=peer), [])
            _expect_republished_type_error(c, uri, peer)


def _changed_package_origin(qq):
    with TemporaryDirectory(prefix="qq-lsp-save-origin-") as temp:
        root = Path(temp).resolve()
        main = root / "src/main.qq"
        helper = root / "src/nested/helper.qq"
        helper.parent.mkdir(parents=True)
        (root / "qq.toml").write_text('name="app"\n', encoding="utf-8")
        manifest = helper.parent / "qq.toml"
        source = ("import nested/helper\nread_public() uint: helper.public_value()\n"
                  "read_package() uint: helper.package_value()\n")
        peer = "public_value() uint: 1\npkg package_value() uint: 2\n"
        main.write_text(source, encoding="utf-8")
        helper.write_text(peer, encoding="utf-8")
        uri = main.as_uri()
        column = len("read_public() uint: helper.")
        target = {"uri": helper.as_uri(), "range": span(0, 0, len("public_value"))}
        with _server(qq, root) as (c, _):
            _expect(c.edit("Open", source, 1, uri), [])
            _expect(c.definition(1, column, uri), target)
            # Keep both loaded files and the import target fixed while their package boundary changes.
            manifest.write_text('name="nested"\nsrc="."\n', encoding="utf-8")
            diagnostics = c.edit("Save", v=1, uri=uri)
            require(len(diagnostics) == 1 and "private to package" in diagnostics[0]["message"],
                    diagnostics)
            _expect(c.definition(1, column, uri), target)
            with _server(qq, root) as (fresh, _):
                _expect(fresh.edit("Open", source, 1, uri), diagnostics)
                _expect(fresh.definition(1, column, uri), target)
            manifest.unlink()
            _expect(c.edit("Save", v=1, uri=uri), [])
            _expect(c.definition(1, column, uri), target)


def _inactive_import(qq):
    with TemporaryDirectory(prefix="qq-lsp-switch-") as temp:
        root = Path(temp).resolve() / "source"
        root.mkdir()
        alias = root.with_name("alias")
        folders = (root, alias) if _directory_alias(alias, root) else ()
        dep = root / "dep.qq"
        first, second = (root / "main.qq").as_uri(), "untitled:buffer.qq"
        stub = "/// Old value.\nvalue() uint: 1\n// line\n"
        moved = "// line\n/// New value.\nvalue() uint: 2\n"
        src = "import dep\nread() uint: dep.value()\n"
        col = len("read() uint: dep.")
        local = "/// Local value.\nlocal() uint: 3\n"
        dep.write_text(stub, encoding="utf-8")
        with _server(qq, root, folders=folders) as (c, _):
            _expect(c.edit("Open", local, 1, second), [])
            _expect(c.edit("Open", src, 1, first), [])
            require("Local value." in (other := c.hover(1, 1, second) or ""), other)
            require("Old value." in (old := c.hover(1, col, first) or ""), old)
            # A mixed request sequence uses one snapshot until the next switch.
            stamp = dep.stat()
            dep.write_text(moved, encoding="utf-8")
            os.utime(dep, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            c.call("textDocument/documentSymbol", {"textDocument": {"uri": first}})
            c.at("completion", 1, col, first)
            _expect(c.definition(1, col, first), {"uri": dep.as_uri(), "range": span(1, 0, 5)})
            _expect(c.hover(1, 1, second), other)
            require("New value." in (new := c.hover(1, col, first) or ""), new)
            _expect(c.definition(1, col, first), {"uri": dep.as_uri(), "range": span(2, 0, 5)})
            _expect(c.hover(1, 1, second), other)
            _expect(c.hover(1, col, first), new)
            # An unrelated notification preserves the active spelling of a workspace root.
            c.send("$/cancelRequest", {"id": 909})
            hit, = c.call("workspace/symbol", {"query": "value"})
            _expect(hit["location"]["uri"], dep.as_uri())
            _expect(c.edit("Change", local.replace("Local", "Changed"), 2, second), [])
            require("Changed value." in (changed := c.hover(1, 1, second) or ""), changed)
            _expect(c.hover(1, col, first), new)
            _expect(c.edit("Close", uri=first), [])
            _expect(c.hover(1, 1, second), changed)
            dep.write_text(stub, encoding="utf-8")
            # Closing an overlay moves its cached importer onto the same document index.
            peer = dep.as_uri()
            _expect(c.edit("Open", moved, 1, peer), [])
            _expect(c.edit("Open", src, 2, first), [])
            require("New value." in (note := c.hover(2, 1, peer) or ""), note)
            _expect(c.hover(1, col, first), new)
            _expect(c.edit("Close", uri=peer), [])
            _expect(c.receive(first, 2)["params"]["diagnostics"], [])
            _expect(c.definition(1, col, first), {"uri": peer, "range": span(1, 0, 5)})
            _expect(c.hover(1, col, first), old)
            _expect(c.hover(1, 1, second), changed)


def check_save(qq):
    _inactive_import(qq)
    _closed_import(qq)
    _watched_changes(qq)
    _local_shadow(qq)
    for watch in (False, True):
        for manifest in (True, False):
            _project(qq, change_manifest=manifest, watched=watch)
    _changed_binding(qq)
    _changed_package_origin(qq)
    _newly_missing_peer(qq)
    _missing_alias(qq)
    _save_refreshes_dependents(qq)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    check_save(parser.parse_args().qq.resolve())
    print("LSP save synchronization passed")
