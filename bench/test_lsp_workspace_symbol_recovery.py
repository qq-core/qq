#!/usr/bin/env python3
"""Check workspace symbol recovery and project discovery without a workspace root."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .lsp_harness import require, span, units
    from .lsp_test_server import ROOT, server
else:
    from lsp_harness import require, span, units
    from lsp_test_server import ROOT, server


HEAD = (
    "struct RecoveryBox: value uint\r\n"
    'const _mark="é🙂"; RecoveryBox.recover_method() uint { self.value }; // end;\r\n'
)
AFTER = "recover_after() uint: 3\r\n"
DECOY = "recover_in_literal() uint: 0"


def symbol(uri, name, line=0, pos=0, *, kind=12, label=None):
    return {"name": label or name, "kind": kind,
            "location": {"uri": uri, "range": span(line, pos, pos + len(name))}}


def search(client, label, query, *expected):
    hits = client.call("workspace/symbol", {"query": query})
    key = lambda hit: hit["name"]
    require(sorted(hits, key=key) == sorted(expected, key=key), (label, query, hits, expected))


def check(qq, root):
    draft = root / "draft 🙂.qq"
    uri = draft.as_uri()
    peer = root / "peer.qq"
    peer.write_text("recover_peer() uint: 0\n", encoding="utf-8")
    draft_line = f'draft() str: "{DECOY}\r\n'
    draft.write_bytes((HEAD + draft_line + AFTER).encode("utf-8"))

    peer_hit = symbol(peer.as_uri(), "recover_peer")
    pos = units(HEAD.splitlines()[1].split("recover_method")[0])
    method = symbol(uri, "recover_method", 1, pos, kind=6, label="RecoveryBox.recover_method")
    tall = symbol(uri, "recover_tall", 2)
    limit = "recover_tall() uint: 1" + "+1" * 256
    after = symbol(uri, "recover_after", 3)

    caps = {"textDocument": {"documentSymbol": {"hierarchicalDocumentSymbolSupport": True}}}
    with server(qq, root, rootUri=root.as_uri(), capabilities=caps) as client:
        search(client, "disk with unfinished ordinary string", "recover_", method, after, peer_hit)
        for version, (label, tail, wanted, code) in enumerate((
            ("ordinary EOF", f'draft() str: "{DECOY}', [method], "E003"),
            ("raw", f'draft() str: r##"wrong close "#\r\n{DECOY}\r\n', [method], "E003"),
            ("interpolation", f'draft() str: f"open {{\r\n{DECOY}\r\n', [method], "E003"),
            ("f-string text", f'draft() str: f"{DECOY}\r\n' + AFTER, [method, after], "E003"),
            ("repaired raw", f'draft() str: r#"{DECOY}"#\r\n' + AFTER, [method, after], None),
            ("depth limit", limit + "+1\r\n" + AFTER, [method], "E020"),
            ("deep format", 'recover_tall() str: f"{1' + "+1" * 257 + '}"\r\n' + AFTER, [method, after], "E020"),
            ("repaired depth", limit + "\r\n" + AFTER, [method, tall, after], None),
            ("mixed errors", draft_line + f"🙂{DECOY}\r\n" + AFTER, [], "E006"),
        ), 1):
            diagnostics = client.edit("Open" if version == 1 else "Change", HEAD + tail, version, uri)
            require(code in {d["code"] for d in diagnostics} if code else not diagnostics,
                    (label, diagnostics))
            search(client, label, "recover_", *wanted, peer_hit)
            if code == "E020":
                rows = client.call("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
                row, = (r for r in rows if r["name"] == method["name"])
                require(row["range"]["end"] == {"line": 1, "character": units(HEAD.splitlines()[1])}, row)
            if method in wanted:
                search(client, label, "RECOVERYBOX.RECOVER_METHOD", method)
        client.edit("Close", uri=uri)
        search(client, "closed again", "recover_", method, after, peer_hit)


def rootless(qq, root):
    def open_clean(client, uri, text):
        diagnostics = client.edit("Open", text, 1, uri)
        require(not diagnostics, (uri, diagnostics))

    launch = root / "launch"
    launch.mkdir()
    project = root / "project"
    source = project / "code"
    source.mkdir(parents=True)
    (project / "qq.toml").write_text('entry = "code/source.qq"\nsrc = "code"\n')
    (project / "decoy.qq").write_text("scope_probe_project_decoy() uint: 2\n")
    (launch / "decoy.qq").write_text("scope_probe_launch_decoy() uint: 3\n")
    local = source / "source.qq"
    text = "scope_probe_real() uint: 1\n"
    local.write_text(text)
    uri = local.as_uri()
    untitled = "untitled:Untitled-1"
    virtual = "virtual_only() uint: 0\n"
    name = "scope_probe_real"
    query = "scope_probe_"
    expected = [symbol(uri, name)]

    cases = [
        ("local first", [(uri, text), (untitled, virtual)], {}, expected),
        ("untitled first", [(untitled, virtual), (uri, text)], {"workspaceFolders": None}, expected),
        ("explicit root", [(untitled, virtual)], {"rootUri": source.as_uri()}, expected),
        ("explicit empty folders", [(uri, text)], {"rootUri": source.as_uri(), "workspaceFolders": []}, []),
    ]
    for label, opens, params, want in cases:
        with server(qq, launch, **params) as client:
            for opened, contents in opens:
                open_clean(client, opened, contents)
            if label == "untitled first":
                hover = client.hover(0, 4, uri)
                require(hover and name + "() uint" in hover, (label, hover))
            search(client, label, query, *want)
            if label == "untitled first":
                diagnostics = client.edit("Close", uri=untitled)
                require(not diagnostics, (label, diagnostics))
                search(client, "after closing untitled", query, *expected)

    # Scanning the launch directory would exceed the file size limit.
    oversized = launch / "oversized.qq"
    oversized.write_text("//" + "x" * (1024 * 1024))
    with server(qq, launch) as client:
        open_clean(client, untitled, virtual)
        search(client, "virtual only", query)

    (project / "qq.toml").write_text("src = 2\n")
    oversized.unlink()
    with server(qq, launch) as client:
        open_clean(client, untitled, virtual)
        diagnostic, = client.edit("Open", text, 1, uri)
        require(diagnostic["code"] == "E001", diagnostic)
        reply = client.request_raw("workspace/symbol", {"query": query})
        require("result" not in reply and reply.get("error") == {
            "code": -32803, "message": "cannot discover the project source directory",
        }, reply)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    qq = parser.parse_args().qq.resolve()
    for test in (check, rootless):
        with TemporaryDirectory(prefix="qq-lsp-symbols-") as temp:
            test(qq, Path(temp).resolve())
    print("Workspace symbol recovery and rootless project discovery passed")


if __name__ == "__main__":
    main()
