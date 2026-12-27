#!/usr/bin/env python3
"""Check save synchronization against disk resolution and editor overlays."""
import argparse
from contextlib import contextmanager
import errno
import os
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .lsp_harness import Client, ROOT, span, stdio_process
else:
    from lsp_harness import Client, ROOT, span, stdio_process


@contextmanager
def _server(qq, root):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_CACHE=str(root / "cache"))
    with stdio_process([qq, "lsp"], cwd=root, env=settings) as proc:
        c = Client(proc)
        options = {"rootUri": root.as_uri(), "capabilities": {"textDocument": {
            "synchronization": {"didSave": True},
        }}}
        sync = c.call("initialize", options)["capabilities"]["textDocumentSync"]
        c.send("initialized", {})
        yield c, sync
        assert c.call("shutdown", None) is None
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
            assert not c.edit("Open", source, 1, uri)
            assert c.definition(1, col, uri) == target(0)
            line = "// edited in the editor\n"
            c.send("textDocument/didChange", {"textDocument": {"uri": uri, "version": 2},
                                               "contentChanges": [{"range": span(1, 0, 0), "text": line}]})
            assert not c.receive(uri, 2)["params"]["diagnostics"]
            edited = source.replace("\n", "\n" + line, 1)
            main.write_text(edited, encoding="utf-8")

            # Exercise the same notification an ordinary client sends. Sending it
            # even on an older server isolates the stale snapshot from negotiation.
            assert not c.edit("Save", v=2, uri=uri)
            assert c.definition(2, col, uri) == target(0)
            stamp = helper.stat()
            helper.write_text(moved, encoding="utf-8")
            os.utime(helper, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            assert not c.edit("Save", v=2, uri=uri)
            actual = c.definition(2, col, uri)
            assert actual == target(1), actual
            assert sync == {"openClose": True, "change": 2, "save": True}, sync
            for _ in range(3):
                assert not c.edit("Save", v=2, uri=uri)
                assert c.definition(2, col, uri) == target(1)

            helper.write_text(moved.replace("increment", "different"), encoding="utf-8")
            diagnostic, = c.edit("Save", v=2, uri=uri)
            assert "increment" in diagnostic["message"], diagnostic
            assert c.definition(2, col, uri) is None
            helper.write_text(moved, encoding="utf-8")
            assert not c.edit("Save", v=2, uri=uri)
            assert c.definition(2, col, uri) == target(1)

            overlay_uri = peer.replace("file://", "file://localhost", 1)
            assert not c.edit("Open", "\n" + moved, 1, overlay_uri)
            assert not c.receive(uri, 2)["params"]["diagnostics"]
            helper.write_text(initial, encoding="utf-8")
            assert not c.edit("Save", v=2, uri=uri)
            assert c.definition(2, col, uri) == target(2, overlay_uri)
            assert not c.edit("Close", uri=overlay_uri)
            assert not c.receive(uri, 2)["params"]["diagnostics"]
            assert not c.edit("Save", "\n" + edited, 2, uri)
            assert c.definition(3, col, uri) == target(0)


def _local_shadow(qq):
    with TemporaryDirectory(prefix="qq-lsp-shadow-") as temp:
        root = Path(temp).resolve()
        main = root / "main.qq"
        source = "import std/math\nrun() uint: math.abs_i(-1)\n"
        main.write_text(source, encoding="utf-8")
        uri, col = main.as_uri(), len("run() uint: math.")
        local = root / "std" / "math.qq"
        with _server(qq, root) as (c, _):
            assert not c.edit("Open", source, 1, uri)
            sdk = c.definition(1, col, uri)
            assert sdk and sdk["uri"] == (ROOT / "std" / "math.qq").resolve().as_uri(), sdk
            local.parent.mkdir()
            local.write_text("abs_i(x int) uint: 1\n", encoding="utf-8")
            assert not c.edit("Save", v=1, uri=uri)
            actual = c.definition(1, col, uri)
            assert actual == {"uri": local.as_uri(), "range": span(0, 0, 5)}, actual
            local.unlink()
            assert not c.edit("Save", v=1, uri=uri)
            assert c.definition(1, col, uri) == sdk


def _project(qq, change_manifest):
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
            assert not c.edit("Open", source, 1, uri)
            left_target = {"uri": left.as_uri(), "range": span(0, 0, 5)}
            assert c.definition(1, col, uri) == left_target
            path = manifest if change_manifest else lock
            initial = path.read_bytes()
            updated = initial.replace(b'"left"', b'"next"') if change_manifest else b"[" + initial[1:]
            stamp = path.stat()
            path.write_bytes(updated)
            os.utime(path, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
            diagnostics = c.edit("Save", v=1, uri=uri)
            if change_manifest:
                assert not diagnostics, diagnostics
                actual = c.definition(1, col, uri)
                assert actual == {"uri": right.as_uri(), "range": span(0, 0, 5)}, actual
            else:
                assert [d["code"] for d in diagnostics] == ["E001"], diagnostics
                assert "lock_bad_line" in diagnostics[0]["message"], diagnostics
            path.write_bytes(initial)
            assert not c.edit("Save", v=1, uri=uri)
            assert c.definition(1, col, uri) == left_target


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
            assert not c.edit("Open", source, 1, uri)
            assert c.definition(3, col, uri) == {"uri": left.as_uri(), "range": span(0, 0, 5)}
            # Both files are already loaded. Only the third import changes its binding.
            alias.unlink()
            alias.symlink_to(right.parent, target_is_directory=True)
            diagnostics = c.edit("Save", v=1, uri=uri)
            assert [d["code"] for d in diagnostics] == ["E116"], diagnostics
            assert c.definition(3, col, uri) == {"uri": right.as_uri(), "range": span(0, 0, 5)}


def _expect_republished_type_error(c, uri, active):
    # Drain notifications without requesting analysis of the document under test.
    c.call("textDocument/documentSymbol", {"textDocument": {"uri": active}})
    diagnostics = c.published[uri]["diagnostics"]
    assert [d["code"] for d in diagnostics] == ["E116"], diagnostics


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
            assert not c.edit("Open", source, 1, uri)
            assert c.definition(3, col, uri) == target
            # The second alias now misses. The fallback still binds the same module.
            alias.unlink()
            alias.mkdir()
            assert not c.edit("Save", v=1, uri=uri)
            assert c.definition(3, col, uri) == target
            assert not c.edit("Open", 'value() str: "overlay"\n', 1, peer)
            _expect_republished_type_error(c, uri, peer)
            assert c.definition(3, col, uri) == {"uri": peer, "range": span(0, 0, 5)}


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
            assert not c.edit("Open", helper_text, 1, peer)
            assert not c.edit("Open", source, 1, uri)
            # Park the checked snapshot and diagnostics on the unchanged helper.
            assert not c.edit("Change", helper_text, 2, peer)
            common.write_text('value() str: "changed"\n', encoding="utf-8")
            assert not c.edit("Save", v=2, uri=peer)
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
            assert not c.edit("Open", source, 1, uri)
            assert c.definition(1, column, uri) == target
            # Keep both loaded files and the import target fixed while their package boundary changes.
            manifest.write_text('name="nested"\nsrc="."\n', encoding="utf-8")
            diagnostics = c.edit("Save", v=1, uri=uri)
            assert len(diagnostics) == 1 and "private to package" in diagnostics[0]["message"], diagnostics
            assert c.definition(1, column, uri) == target
            with _server(qq, root) as (fresh, _):
                assert fresh.edit("Open", source, 1, uri) == diagnostics
                assert fresh.definition(1, column, uri) == target
            manifest.unlink()
            assert not c.edit("Save", v=1, uri=uri)
            assert c.definition(1, column, uri) == target


def check_save(qq):
    _closed_import(qq)
    _local_shadow(qq)
    _project(qq, change_manifest=True)
    _project(qq, change_manifest=False)
    _changed_binding(qq)
    _changed_package_origin(qq)
    _newly_missing_peer(qq)
    _save_refreshes_dependents(qq)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    check_save(parser.parse_args().qq.resolve())
    print("LSP save synchronization passed")
