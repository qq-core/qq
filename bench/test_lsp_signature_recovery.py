#!/usr/bin/env python3
"""Check typed signature help before a call's closing parenthesis is entered."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .lsp_harness import ROOT, require, span, units
    from .lsp_test_server import server
else:
    from lsp_harness import ROOT, require, span, units
    from lsp_test_server import server


MODEL = """struct Record: value uint
/// Combine the record value.
Record.mix(a uint, b uint=2, c uint=3) uint: value+a+b+c
Record.required(left uint, right uint) uint: value+left+right
struct Unrelated: n uint
Unrelated.mix(other int) int: other
"""
CALLER = """outer(first uint, rest uint=0) uint: first+rest
call(r m.Record, cb Fn(uint,uint) uint):
"""
MIX = {
    "label": "Record.mix(a uint, b uint = 2, c uint = 3) uint",
    "documentation": "Combine the record value.",
    "parameters": [{"label": param} for param in ("a uint", "b uint = 2", "c uint = 3")],
}
REQUIRED = {
    "label": "Record.required(left uint, right uint) uint",
    "parameters": [{"label": "left uint"}, {"label": "right uint"}],
}
CALLBACK = {
    "label": "cb(uint, uint) uint",
    "parameters": [{"label": "uint"}, {"label": "uint"}],
}


def split(source):
    before, after = source.split("@")
    return before + after, before.count("\n"), units(before.rsplit("\n", 1)[-1])


def signature(client, uri, version, source, wanted, active=0, broken=False):
    text, line, column = split(source)
    diags = client.edit("Open" if version == 1 else "Change", text, version, uri)
    parses = [d for d in diags if d["code"] == "E010"]
    require(bool(parses) == broken, (source, diags))
    for _ in range(2):
        actual = client.at("signatureHelp", line, column, uri)
        if wanted is None:
            require(actual is None, (source, actual, diags))
        else:
            require(actual is not None and actual["signatures"] == [wanted]
                    and actual.get("activeParameter", 0) == active, (source, actual, diags))
        published = client.published[uri]
        require(published["version"] == version and published["diagnostics"] == diags, published)


def check_file(qq, root):
    uri = (root / "call.qq").as_uri()
    peer = root / "model.qq"
    peer.write_text("struct Record: missing uint\n", encoding="utf-8")
    header = "import model as m\n"
    cases = (
        (" _=r.mix(@", " _=r.mix(@)", MIX, 0),
        (" _=r.mix(1, @2", " _=r.mix(1, @2)", MIX, 1),
        (" _=r.mix(1, c=@8, // comment )", " _=r.mix(1, c=@8,) // comment )", MIX, 2),
        (" _=r.mix(c=8, @", " _=r.mix(c=8, @)", MIX, 0),
        (" _=outer(3, (r.mix(1, @", " _=outer(3, (r.mix(1, @)))", MIX, 1),
        (" _=outer(3, r.mix(1, @2) // )", " _=outer(3, r.mix(1, @2)) // )", MIX, 1),
        (" _=r.mix(1, // )\n  @", " _=r.mix(1, // )\n  @)", MIX, 1),
        (" _=r.required(1,@", " _=r.required(1,@)", REQUIRED, 1),
        (" _=cb(1, @", " _=cb(1, @2)", CALLBACK, 1),
    )
    with server(qq, root, rootUri=root.as_uri()) as client:
        require(not client.edit("Open", MODEL, 1, peer.as_uri()), client.published)
        version = 0
        for pending, closed, wanted, active in cases:
            for tail, broken in ((closed, False), (pending, True)):
                version += 1
                signature(client, uri, version, header + CALLER + tail + "\n", wanted, active, broken)

        for source in (
            CALLER + " _=r.mix(1, // no signature here @\n",
            CALLER + " _=r.mix(1, @\n\ninvalid() uint: ]\n",
            CALLER + " _=r.mix(1, @2)\n\nindependent() uint: outer(3,\n",
        ):
            version += 1
            signature(client, uri, version, header + source, None, broken=True)

        # The UTF-16 edit must still apply to the original CRLF snapshot.
        stem = 'call(r m.Record) uses alloc { _=f"é🙂"; _=r.mix(1, '
        version += 1
        signature(client, uri, version, header.replace("\n", "\r\n") + stem + "@ }\r\n",
                  MIX, 1, broken=True)
        client.send("textDocument/didChange", {
            "textDocument": {"uri": uri, "version": version + 1},
            "contentChanges": [{"range": span(1, units(stem), units(stem)), "text": ")"}],
        })
        diags = client.receive(uri, version + 1)["params"]["diagnostics"]
        require(not diags, diags)

        # A virtual file has pool-owned text and may shadow a top-level function.
        virtual = "untitled:signature.qq"
        stem = "cb(text str) str: text\ncall(cb Fn(uint,uint) uint):\n _=cb(1, @"
        signature(client, virtual, 1, stem, CALLBACK, 1, broken=True)
        signature(client, virtual, 2, stem + "2)", CALLBACK, 1)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-lsp-signature-") as directory:
        check_file(args.qq.resolve(), Path(directory).resolve())
    print("Signature help preserves call selection and parameter order in unfinished calls")


if __name__ == "__main__":
    main()
