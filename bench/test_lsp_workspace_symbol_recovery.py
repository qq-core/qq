#!/usr/bin/env python3
"""Keep workspace symbols available while a string literal is unfinished."""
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
    'const _mark="é🙂"; RecoveryBox.recover_method() uint: self.value\r\n'
)
AFTER = "recover_after() uint: 3\r\n"
DECOY = "recover_in_literal() uint: 0"


def check(qq, root):
    draft = root / "draft 🙂.qq"
    uri = draft.as_uri()
    peer = root / "peer.qq"
    peer.write_text("recover_peer() uint: 0\n", encoding="utf-8")
    draft_line = f'draft() str: "{DECOY}\r\n'
    draft.write_bytes((HEAD + draft_line + AFTER).encode("utf-8"))

    def symbol(name, label, kind, at, pos, source=uri):
        return {"name": label, "kind": kind,
                "location": {"uri": source, "range": span(at, pos, pos + len(name))}}

    peer_hit = symbol("recover_peer", "recover_peer", 12, 0, 0, peer.as_uri())
    method = symbol("recover_method", "RecoveryBox.recover_method", 6, 1,
                    units(HEAD.splitlines()[1].split("recover_method")[0]))
    after = symbol("recover_after", "recover_after", 12, 3, 0)

    def search(client, label, query, *expected):
        hits = client.call("workspace/symbol", {"query": query})
        key = lambda hit: hit["name"]
        require(sorted(hits, key=key) == sorted(expected, key=key), (label, query, hits, expected))

    with server(qq, root, rootUri=root.as_uri()) as client:
        search(client, "disk with unfinished ordinary string", "recover_", method, after, peer_hit)
        for version, (label, tail, wanted, code) in enumerate((
            ("ordinary EOF", f'draft() str: "{DECOY}', [method], "E003"),
            ("raw", f'draft() str: r##"wrong close "#\r\n{DECOY}\r\n', [method], "E003"),
            ("interpolation", f'draft() str: f"open {{\r\n{DECOY}\r\n', [method], "E003"),
            ("f-string text", f'draft() str: f"{DECOY}\r\n' + AFTER, [method, after], "E003"),
            ("repaired raw", f'draft() str: r#"{DECOY}"#\r\n' + AFTER, [method, after], None),
            ("mixed errors", draft_line + f"🙂{DECOY}\r\n" + AFTER, [], "E006"),
        ), 1):
            diagnostics = client.edit("Open" if version == 1 else "Change",
                                      HEAD + tail, version, uri)
            require(code in {d["code"] for d in diagnostics} if code else not diagnostics,
                    (label, diagnostics))
            search(client, label, "recover_", *wanted, peer_hit)
            if method in wanted:
                search(client, label, "RECOVERYBOX.RECOVER_METHOD", method)
        client.edit("Close", uri=uri)
        search(client, "closed again", "recover_", method, after, peer_hit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-lsp-symbol-recovery-") as temp:
        check(args.qq.resolve(), Path(temp).resolve())
    print("Workspace symbols survive unfinished strings without indexing literal text")


if __name__ == "__main__":
    main()
