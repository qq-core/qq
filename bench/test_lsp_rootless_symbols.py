#!/usr/bin/env python3
"""Keep workspace symbol search anchored to a local project in a rootless session."""
import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

if __package__:
    from .test_lsp_incremental import ROOT, server, span
else:
    from test_lsp_incremental import ROOT, server, span


def run(qq):
    def search(c):
        reply = c.request_raw("workspace/symbol", {"query": "scope_probe_"})
        if "result" not in reply:
            return reply["error"]
        return [(hit["name"], hit["location"]) for hit in reply["result"]]

    with TemporaryDirectory(prefix="qq-lsp-rootless-symbols-") as temp:
        root = Path(temp).resolve()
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
        expected = [(name, {"uri": uri, "range": span(0, 0, len(name))})]

        cases = [
            ("local first", [(uri, text), (untitled, virtual)], {}, expected),
            ("untitled first", [(untitled, virtual), (uri, text)], {"workspaceFolders": None}, expected),
            ("explicit root", [(untitled, virtual)], {"rootUri": source.as_uri()}, expected),
            ("explicit empty folders", [(uri, text)], {"rootUri": source.as_uri(), "workspaceFolders": []}, []),
        ]
        results = {}
        for label, opens, params, want in cases:
            with server(qq, launch, **params) as c:
                for opened, contents in opens:
                    assert not c.edit("Open", contents, 1, opened)
                if label == "untitled first":
                    assert name + "() uint" in c.hover(0, 4, uri)
                results[label] = (search(c), want)
                if label == "untitled first":
                    assert not c.edit("Close", uri=untitled)
                    results["after closing untitled"] = (search(c), expected)

        # A scan of the launch directory would encounter this over-budget file.
        (launch / "oversized.qq").write_text("//" + "x" * (1024 * 1024))
        with server(qq, launch) as c:
            assert not c.edit("Open", virtual, 1, untitled)
            results["virtual only"] = (search(c), [])

        (project / "qq.toml").write_text("src = 2\n")
        (launch / "oversized.qq").unlink()
        with server(qq, launch) as c:
            assert not c.edit("Open", virtual, 1, untitled)
            diagnostic, = c.edit("Open", text, 1, uri)
            assert diagnostic["code"] == "E001", diagnostic
            results["invalid inferred project"] = (search(c), {
                "code": -32803, "message": "cannot discover the project source directory",
            })

        assert all(got == want for got, want in results.values()), results


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    run(parser.parse_args().qq.resolve())
    print("LSP rootless workspace symbols passed")
