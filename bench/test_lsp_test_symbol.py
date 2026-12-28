"""Build a named test from the selection reported by the LSP outline."""
import argparse
import os
import subprocess
import tempfile
from pathlib import Path

from lsp_harness import Client, ROOT, require, span, stdio_process, units
from seed_fixture import seed_copy

FIRST = 'test r#"raw "case" 🙂"# {assert(true)}'
SECOND = 'pub test "neighbor" {assert(true)}'
SOURCE = f"/// Attached test docs.\n{FIRST}{SECOND}\n"


def document_symbols(qq, source, settings, tree):
    caps = {"textDocument": {"documentSymbol": {"hierarchicalDocumentSymbolSupport": tree}}}
    uri = source.as_uri()
    with stdio_process([qq, "lsp"], cwd=source.parent, env=settings) as proc:
        client = Client(proc)
        client.call("initialize", {"rootUri": source.parent.as_uri(), "capabilities": caps})
        client.send("initialized", {})
        diagnostics = client.edit("Open", SOURCE, 1, uri)
        require(not diagnostics, diagnostics)
        rows = client.call("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
        client.call("shutdown", None)
        client.send("exit", None)
    return rows


def selection_start(qq, source, settings):
    adjacent = units(FIRST)
    selections = [span(1, 0, 4), span(1, adjacent, adjacent + 3)]
    names = [r'test "raw \"case\" 🙂"', 'test "neighbor"']
    flat = document_symbols(qq, source, settings, False)
    require([row["name"] for row in flat] == names, flat)
    require([row["location"] for row in flat] == [
        {"uri": source.as_uri(), "range": selection} for selection in selections
    ], flat)
    tree = document_symbols(qq, source, settings, True)
    require([row["name"] for row in tree] == names, tree)
    outer = {"start": {"line": 0, "character": 0}, "end": selections[1]["start"]}
    require(tree[0]["range"] == outer, tree)
    require(tree[1]["range"] == span(1, adjacent, adjacent + units(SECOND)), tree)
    require([row["selectionRange"] for row in tree] == selections, tree)
    return tree[0]["selectionRange"]["start"]


def check(qq, qqc, root):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"))
    source = root / "inline_tests.qq"
    source.write_text(SOURCE, encoding="utf-8")
    start = selection_start(qq, source, settings)
    if qqc is not None:
        seed = seed_copy(root / "seed", qqc, forward_to=qq)
        forwarded = selection_start(seed, source, settings)
        require(forwarded == start, (forwarded, start))
    row = SOURCE.splitlines()[start["line"]]
    prefix = row.encode("utf-16-le")[: 2 * start["character"]].decode("utf-16-le")
    selector = f'{start["line"] + 1}:{len(prefix.encode("utf-8")) + 1}'
    out = root / "selected"
    subprocess.run([qq, "dap", "--build-test", out, source, selector, "native"],
                   cwd=root, env=settings, check=True, timeout=30)
    subprocess.run([out, "0"], cwd=root, env=settings, check=True, timeout=10)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_lsp_test_symbol_") as directory:
        check(args.qq.resolve(), args.qqc, Path(directory))
    print("LSP test selection builds and runs")


if __name__ == "__main__":
    main()
