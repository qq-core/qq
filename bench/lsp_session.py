#!/usr/bin/env python3
"""Exercise qq lsp over framed stdio. Add --bench for median request latency."""
import argparse
import json
import os
from pathlib import Path
import statistics
import subprocess
import tempfile
import time

if __package__:
    from .lsp_harness import (
        Client, RENAME_CAPABILITIES, ROOT, URI, VIRTUAL_RENAME, _apply_rename_plan, _rename,
        _rename_client, _rename_offset, _rename_position, _rename_workspace, check, check_bindings,
        check_signatures, check_symbols, require, span, stdio_process, units,
    )
    from .lsp_refactor_cases import check_extraction, check_lsp_rename, check_rename_and_rollback
    from .lsp_workspace_cases import check_analysis_limits, check_function_analysis, check_imports
    from .test_lsp_save import check_save
else:
    from lsp_harness import (
        Client, RENAME_CAPABILITIES, ROOT, URI, VIRTUAL_RENAME, _apply_rename_plan, _rename,
        _rename_client, _rename_offset, _rename_position, _rename_workspace, check, check_bindings,
        check_signatures, check_symbols, require, span, stdio_process, units,
    )
    from lsp_refactor_cases import check_extraction, check_lsp_rename, check_rename_and_rollback
    from lsp_workspace_cases import check_analysis_limits, check_function_analysis, check_imports
    from test_lsp_save import check_save


def check_borrow(c, related):
    def where(line, prefix, token):
        return span(line, units(prefix), units(prefix + token))

    def note(line, prefix, token, message):
        location = {"uri": URI, "range": where(line, prefix, token)}
        return {"location": location, "message": message}

    def links(diag, expected):
        if related:
            require(diag.get("relatedInformation") == expected, diag)
        else:
            require("relatedInformation" not in diag, diag)

    head = "f(flag bool):\r\n x=1\r\n y=2\r\n"
    read = ' _="é🔥"; _=*'
    # Equal byte lengths, different UTF-16 columns in opposite directions.
    for v, (a, b) in enumerate((("🙂", "abcd"), ("abcd", "🙂")), 1):
        decl, write = f' _="{a}"; ', f'  _="{b}"; '
        src = (head + decl + "held=if flag: &x else: &y\r\n if flag:\r\n"
               + write + "x=3\r\n else:\r\n  y=4\r\n x=5\r\n" + read + "held\r\n")
        diag, = c.edit("Open" if v == 1 else "Change", src, v)
        require(diag["code"] == "E130" and diag["range"] == where(9, read, "held"), diag)
        expected = [note(5, write, "x", "Borrow invalidated here"), note(3, decl, "held", "View declared here")]
        links(diag, expected)
    other = "file:///tmp/other/qq%20editor.qq"
    require(not c.edit("Open", "import std/str\nother() uint: 1\n", 1, other), other)
    require(c.edit("Save", v=2) == [diag], diag)
    require(not c.edit("Close", uri=other), other)
    # Two matching loops leave the compiler without a unique origin.
    ambiguous = "run(s []*uint):\n for p in s:\n  for q in s:\n   _=q\n   s[0]=p\n"
    diag, = c.edit("Change", ambiguous, 3)
    require(diag["code"] == "E130" and "relatedInformation" not in diag, diag)

    owner = "struct Owner: n uint\r\nOwner.close(): _=n\r\nconsume(o Owner): o.close()\r\n"
    decl, move, read = ' _="🦉"; ', ' _="é⭐"; consume(', ' _="😅"; _='
    rebound = (owner + "work() {\r\n a=Owner{1}\r\n consume(a)\r\n" + decl + "a=Owner{2}\r\n"
               + move + "a)\r\n" + read + "a.n\r\n}\r\n")
    diag, = c.edit("Change", rebound, 4)
    require(diag["code"] == "E123" and diag["range"] == where(8, read, "a"), diag)
    expected = [note(7, move, "a", "owner moved here"), note(6, decl, "a", "owner created here")]
    links(diag, expected)
    managed = owner + "work():\r\n use a=Owner{1}\r\n a.close()\r\n"
    diag, = c.edit("Change", managed, 5)
    expected = [note(4, " ", "use", "cleanup scheduled here")]
    require(diag["code"] == "E123", diag)
    links(diag, expected)
    require(not c.edit("Change", managed.replace(" a.close()", " _=a.n"), 6), managed)
    # Keep both the view name and its initializer. Show the invalidating move only once.
    bind, transfer = ' _="é🙂"; ', ' _="😅"; b='
    held = (owner + "Owner.view() *uint: &n\r\nwork() {\r\n" + decl + "a=Owner{1}\r\n"
            + bind + "held=a.view()\r\n")
    diag, = c.edit("Change", held + transfer + "a\r\n _=*held\r\n b.close()\r\n}\r\n", 7)
    expected = [note(7, transfer, "a", "Borrow invalidated here"), note(6, bind, "held", "View declared here"),
                note(6, bind + "held=", "a", "borrow starts here"), note(5, decl, "a", "owner created here")]
    require(diag["code"] == "E130" and diag["range"] == where(8, " _=*", "held"), diag)
    links(diag, expected)
    deferred = held + " defer: _=*held\r\n" + transfer + "a\r\n b.close()\r\n}\r\n"
    diag, = c.edit("Change", deferred, 8)
    require(diag["code"] == "E130" and diag["range"] == where(7, " defer: _=*", "held"), diag)
    expected[0] = note(8, transfer, "a", "Borrow invalidated here")
    expected.insert(3, note(7, " ", "defer", "cleanup scheduled here"))
    links(diag, expected)
    loop = "run(s []*uint):\n for p in s:\n  s[0]=p\n"
    diag, = c.edit("Change", loop, 9)
    require(diag["code"] == "E130", diag)
    links(diag, [note(1, " ", "for", "iteration starts here")])
    require(not c.edit("Close"), URI)


def check_fixes(c):
    def actions(uri, diagnostics, **filters):
        params = {"textDocument": {"uri": uri}, "range": diagnostics[0]["range"],
                  "context": {"diagnostics": diagnostics, **filters}}
        return c.call("textDocument/codeAction", params) or []

    def fixes(uri, version, diagnostics, **filters):
        results = []
        for action in actions(uri, diagnostics, **filters):
            assert action["kind"] == "quickfix" and action["title"], action
            diagnostic, = action["diagnostics"]
            require(diagnostic in diagnostics, (action, diagnostics))
            change, = action["edit"]["documentChanges"]
            assert change["textDocument"] == {"uri": uri, "version": version}, change
            results.append(sorted((e["newText"], e["range"]) for e in change["edits"]))
        return sorted(results)

    prefix = 'main() { _="π🙂"; _='
    src = 'word() str!empty: "ab"\r\n' + prefix + 'word()[0] }\r\n'
    indexed = c.edit("Open", src, 4)
    assert [d["code"] for d in indexed] == ["E112"], indexed
    col = units(prefix)
    group = [[("(", span(1, col, col)), ("?)", span(1, col + 6, col + 6))]]
    assert fixes(URI, 4, indexed, only=["quickfix"]) == group
    assert not fixes(URI, 4, indexed, only=["source.fixAll"])
    assert not fixes(URI, 4, indexed, only=["quickfix", None])

    other = (ROOT / "bench" / "qq editor.qq").as_uri()
    shared = c.edit("Open", 'send()!busy { puts("retry"); fail closed }\n', 8, other)
    assert {d["code"] for d in shared} == {"E104", "E105"}, shared
    at = span(0, 11, 11)
    assert fixes(other, 8, shared) == [[(" uses io", at)], [("|closed", at)]]
    c.send("textDocument/didChange", {"textDocument": {"uri": URI, "version": 3},
                                      "contentChanges": [{"text": "main(): _=0"}]})
    assert fixes(URI, 4, indexed) == group
    assert not c.edit("Change", "import std/os\n" + src.replace("word()[0]", "42"), 5)
    assert not fixes(URI, 5, indexed)
    imported = c.edit("Change", "import std/os\r\n" + src, 9, other)
    assert [d["code"] for d in imported] == ["E112"], imported
    assert fixes(other, 9, imported) == [[("(", span(2, col, col)), ("?)", span(2, col + 6, col + 6))]]
    manual = c.edit("Change", 'send()!busy { _="retry".ptr; fail closed }\n', 10, other)
    assert {d["code"] for d in manual} == {"E104", "E105"} and fixes(other, 10, manual) == [[("|closed", at)]], manual

    header = '  if "π🙂".len>0:'
    branch = "read() uint!bad: fail bad\r\nchoose() uint:\r\n read() !bad: {\r\n" + header + "\r\n   return 7\r\n  0\r\n }\r\n"
    errors = c.edit("Change", branch, 11, other)
    join = {"start": {"line": 3, "character": units(header)}, "end": {"line": 4, "character": 3}}
    require([d["code"] for d in errors] == ["E016"] and fixes(other, 11, errors) == [[(" ", join)]], errors)
    action, = actions(other, errors)
    require(action["title"] == "Replace with a space", action)
    require(not c.edit("Change", branch.replace(":\r\n   return", ": return"), 12, other), errors)

    prefix = ' _="π🙂"; take(4'
    call = ("struct Box: n uint\r\ntake(a uint,b const *Box) uint: a+b.n\r\nf(x Box) uint:\r\n"
            + prefix + " // keep\r\n  &x)\r\n")
    errors = c.edit("Change", call, 13, other)
    at = units(prefix)
    require([d["code"] for d in errors] == ["E111"], errors)
    require(fixes(other, 13, errors) == [[(",", span(3, at, at))]], errors)
    action, = actions(other, errors)
    require(action["title"] == "Insert comma before the next argument", action)
    require(not c.edit("Change", call.replace("4 ", "4, "), 14, other), errors)
    require(not actions(other, errors), errors)

    for version, (code, source, typo, name) in enumerate((
        ("E115", 'struct R: label str, count uint\r\nf() R: R{label="é中🙂" coutn=3}', "coutn", "count"),
        ("E115", 'struct R: label str, count uint\r\nf() R: R{label="🙂π🙂e\u0301😀" coun=3}', "coun", "count"),
        ("E107", "enum E: Ready, Done\nf() E: .Raedy", "Raedy", "Ready"),
        ("E108", "f(total ?uint) uint {\nif value=total {\nvaleu\n} else: 1\n}", "valeu", "value"),
        ("E109", "struct R: count uint\nf(t R) uint: t.counnt", "counnt", "count"),
        ("E109", "f(arr uint[2]) uint: (arr.\nlne)", "lne", "len"),
        ("E017", 'peek() byte:{ // π🙂\r\n buf byte[2]=[1,2]\r\n buf[0]\r\n}\r\n', ":", " "),
        ("E017", 'main() {\r\n _="π🙂"; ready=true; x=8; _=if ready:{x >>= 1; x} else { 0 } }\r\n', ":", " "),
        ("E017", 'main() { _="π🙂"; ready=true; x=8; _=if ready: {\r\n assert(x>0)\r\n x >>= 1\r\n x\r\n} else { 0 } }\r\n', ":", ""),
    ), 6):
        errors = c.edit("Change", source, version)
        assert [d["code"] for d in errors] == [code], errors
        before = source[:source.rindex(typo)]
        col = units(before.rsplit("\n", 1)[-1])
        at = span(before.count("\n"), col, col + len(typo))
        assert errors[0]["range"] == at, errors
        assert fixes(URI, version, errors) == [[(name, at)]], errors
        assert not fixes(URI, version, errors, only=["source.fixAll"])
    version += 1
    ambiguous = c.edit("Change", "struct R: cat,car uint\nf() R: R{cap=1}", version)
    assert ambiguous[0]["code"] == "E115" and not fixes(URI, version, ambiguous)

    version += 1
    record = "struct Node: a uint\r\nrecord(n Node) uint: n.a\r\n"
    spaced = record + 'main() uint { _="π🙂"; record(n=Node\t {a=7}) }\r\n'
    diagnostics = c.edit("Change", spaced, version)
    gap, = diagnostics
    at = units(spaced.splitlines()[2].split("\t ")[0])
    assert gap["code"] == "E111" and gap["range"] == span(2, at, at + 1), gap
    edit = actions(URI, diagnostics, only=["quickfix"])
    assert edit == [{
        "title": "Remove whitespace before '{'",
        "kind": "quickfix",
        "diagnostics": [gap],
        "edit": {"documentChanges": [{
            "textDocument": {"uri": URI, "version": version},
            "edits": [{"range": span(2, at, at + 2), "newText": ""}],
        }]},
    }], edit
    assert not c.edit("Change", spaced.replace("\t {", "{"), version + 1)
    assert not actions(URI, diagnostics)
    arity = c.edit("Change", record + "main() uint: record(Node{a=7}, Node{a=8})", version + 2)
    assert [d["code"] for d in arity] == ["E111"] and not actions(URI, arity), arity
    obsolete = c.edit("Change", "func main(): _=1", version + 3)
    action, = actions(URI, obsolete)
    assert action["title"] == "Remove unexpected keyword", action
    assert fixes(URI, version + 3, obsolete) == [[("", span(0, 0, 5))]], obsolete

    cleanup = ("import std/str\nconsume(b str.Buf) uses alloc: b.close()\nexplicit() uses alloc:\n"
               ' greeting=str.buf_from("héllo")\n defer greeting.close()\n consume(greeting)\n')
    errors = c.edit("Change", cleanup, version + 4)
    moved, = (d for d in errors if d["range"] == span(5, 9, 17))
    require(moved["code"] == "E123" and moved.get("relatedInformation") == [{
        "message": "cleanup scheduled here", "location": {"uri": URI, "range": span(4, 1, 6)},
    }], errors)
    require(fixes(URI, version + 4, [moved]) == [[("greeting.take()", moved["range"])]], errors)
    fixed = cleanup.replace("consume(greeting)", "consume(greeting.take())")
    require(not c.edit("Change", fixed, version + 5) and not actions(URI, [moved]), fixed)

    # Keep the whole edit even when the replacement is too long for a menu.
    for v, (left, right, title) in enumerate((
        ("a", "b", "Replace with (b,a)"),
        ("previous_request_position", "current_request_position", "Replace highlighted code"),
    ), version + 6):
        target, value = f"{left},{right}=", f"{right},{left}"
        swap = f"main() uint:\n {left}=1\n {right}=2\n {target}{value}\n {left}\n"
        diagnostics = c.edit("Change", swap, v)
        action, = actions(URI, diagnostics)
        require(action["title"] == title, action)
        start = units(" " + target)
        expected = [[(f"({value})", span(3, start, start + units(value)))]]
        require(fixes(URI, v, diagnostics) == expected, action)
    assert not c.edit("Close", uri=other)
    assert not c.edit("Close")


def benchmark(c, n):
    src = "".join(f"f{i:04d}(x uint) uint: x+{i}\n" for i in range(800)) + "main(): _=f0001(1)\n"
    changed = src.replace("x+500", "x+900", 1)
    assert not c.edit("Open", src)
    for cmd in ("hover", "save", "change"):
        times = []
        for i in range(n):
            start = time.perf_counter_ns()
            if cmd == "hover":
                assert "uint" in c.hover(799 - i % 3, 1)
            elif cmd == "save":
                assert not c.edit("Save")
            else:
                assert not c.edit("Change", src if i % 2 else changed)
            times.append(time.perf_counter_ns() - start)
        print(json.dumps({"command": cmd, "requests": n, "median_ns": statistics.median(times)}))


def check_symbol_kinds(qq):
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    uri = "untitled:symbol-kinds.qq"
    params = {"textDocument": {"uri": uri}}
    source = "struct Point: x uint\nenum State: Ready\n"
    cases = [(None, (5, 14)), ([], (5, 14)), ([23], (23, 14)), ([22], (5, 22)), ([22, 23], (23, 22))]
    workspace = {"symbol": {"symbolKind": {"valueSet": [22, 23]}}}
    for values, expected in cases:
        for tree in (False, True):
            symbols = {"hierarchicalDocumentSymbolSupport": tree}
            if values is not None:
                symbols["symbolKind"] = {"valueSet": values}
            caps = {"textDocument": {"documentSymbol": symbols}, "workspace": workspace}
            with stdio_process([qq, "lsp"], env=env) as proc:
                c = Client(proc)
                c.call("initialize", {"capabilities": caps})
                c.send("initialized", {})
                diags = c.edit("Open", source, 1, uri)
                if diags:
                    raise AssertionError(diags)
                rows = c.call("textDocument/documentSymbol", params)
                point, member = (rows[0], rows[1]["children"][0]) if tree else (rows[0], rows[3])
                c.call("shutdown", None)
                c.send("exit", None)
                got = point["kind"], member["kind"]
                if got != expected:
                    raise AssertionError((tree, values, got, expected))


def check_lifecycle(qq):
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    uri = "untitled:lifecycle.qq"
    query = {"textDocument": {"uri": uri}}
    opened = {"textDocument": {"uri": uri, "version": 1, "text": "entry() uint: 1"}}

    def error(c, method, params, code):
        reply = c.request_raw(method, params)
        assert reply.get("error", {}).get("code") == code, reply

    with stdio_process([qq, "lsp"], env=env) as proc:
        c = Client(proc)
        c.send("initialize", {})
        c.send("textDocument/didOpen", opened)
        error(c, "textDocument/documentSymbol", query, -32002)
        error(c, "shutdown", None, -32002)
        caps = c.call("initialize", {"capabilities": RENAME_CAPABILITIES})["capabilities"]
        assert caps["documentSymbolProvider"] and caps["renameProvider"]["prepareProvider"], caps
        c.send("initialized", {})
        error(c, "initialize", {}, -32600)
        assert c.at("prepareRename", 0, 0, uri) is None
        error(c, "exit", None, -32601)
        assert c.call("textDocument/documentSymbol", query) == [] and not c.published
        assert not c.edit("Open", "entry() uint: 1", 1, uri)
        assert c.call("textDocument/documentSymbol", query)[0]["name"] == "entry"
        assert c.call("shutdown", None) is None
        c.published.clear()
        c.send("textDocument/didClose", query)
        error(c, "textDocument/documentSymbol", query, -32600)
        error(c, "shutdown", None, -32600)
        assert not c.published
        c.send("exit", None)

    for initialize in (False, True):
        with subprocess.Popen([qq, "lsp"], env=env, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
            c = Client(proc)
            if initialize:
                c.call("initialize", {})
                c.send("initialized", {})
                c.send("shutdown", None)
            else:
                error(c, "shutdown", None, -32002)
            c.send("exit", None)
            out, err = proc.communicate(timeout=10)
            assert (proc.returncode, out, err) == (1, b"", b""), (proc.returncode, out, err)


def run(qq, version, client=None, quickfix=False, n=0):
    env = dict(os.environ, QQ_STD=str(ROOT / "std"))
    with tempfile.TemporaryDirectory() as cache, stdio_process([qq, "lsp"], env=dict(env, QQ_CACHE=cache)) as proc:
        c = Client(proc)
        init = c.call("initialize", {"capabilities": client or {}})
        assert init["serverInfo"]["version"] == version, init["serverInfo"]
        caps = init["capabilities"]
        assert caps["textDocumentSync"] == {"openClose": True, "change": 2, "save": True}
        assert caps.get("positionEncoding", "utf-16") == "utf-16"
        c.send("initialized", {})
        text = (client or {}).get("textDocument", {})
        check_borrow(c, text.get("publishDiagnostics", {}).get("relatedInformation", False))
        if client is None or "documentSymbol" in text:
            assert caps["documentSymbolProvider"], caps
            check_symbols(c, "documentSymbol" in text)
        if quickfix:
            assert caps["codeActionProvider"]["codeActionKinds"] == ["quickfix"], caps
            check_fixes(c)
        else:
            assert not caps.get("codeActionProvider"), caps
        if client is None:
            assert caps["definitionProvider"] is True or isinstance(caps["definitionProvider"], dict), caps
            assert caps["referencesProvider"] and caps["documentHighlightProvider"], caps
            assert isinstance(caps["completionProvider"], dict), caps
            check(c)
            check_analysis_limits(c)
            check_imports(c, qq, dict(env, QQ_CACHE=cache))
            check_function_analysis(c, qq, dict(env, QQ_CACHE=cache))
            check_bindings(c)
            assert {"(", ","} <= set(caps["signatureHelpProvider"]["triggerCharacters"]), caps
            check_signatures(c)
            print("LSP session checks passed", flush=True)
        if n:
            benchmark(c, n)
        assert c.call("shutdown", None) is None
        c.send("exit", None)
        assert not c.pending, c.pending[:500]


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--bench", action="store_true")
    parser.add_argument("--resources", action="store_true", help="also count outstanding CLI allocations on LSP rename")
    parser.add_argument("-n", type=int, default=15)
    args = parser.parse_args()
    if args.n < 1:
        parser.error("choose at least one request")
    qq = args.qq.resolve()
    name, version = subprocess.check_output([qq, "--version"], text=True, timeout=10).strip().split(" ", 1)
    assert name == "qq", name
    check_lifecycle(qq)
    check_symbol_kinds(qq)
    for manifest in ("Cargo.toml", "selfhost/qq.toml"):
        assert f'version = "{version}"' in (ROOT / manifest).read_text().splitlines(), manifest
    literal = {"codeActionKind": {"valueSet": ["quickfix"]}}
    actions = {"textDocument": {"codeAction": {"codeActionLiteralSupport": literal}}}
    changes = {"workspace": {"workspaceEdit": {"documentChanges": True}}}
    run(qq, version, actions)
    symbols = {"hierarchicalDocumentSymbolSupport": True, "symbolKind": {"valueSet": list(range(1, 27))}}
    run(qq, version, {**changes, "textDocument": {"publishDiagnostics": {"relatedInformation": True},
                                                "documentSymbol": symbols}})
    actions["textDocument"]["publishDiagnostics"] = {"relatedInformation": True}
    run(qq, version, {**actions, **changes}, quickfix=True)
    run(qq, version, n=args.n if args.bench else 0)
    check_save(qq)
    with tempfile.TemporaryDirectory(prefix="qq-refactor-") as temp:
        root = Path(temp).resolve()
        rename_qq, expected_stderr = qq, b""
        if args.resources:
            if __package__:
                from .cli_resources import build
            else:
                from cli_resources import build
            res_dir = root / "res"
            res_dir.mkdir()
            rename_qq = build(qq, res_dir, dict(os.environ, QQ_STD=str(ROOT / "std")))
            expected_stderr = b"\nlive=0\n"
        rename_dir = root / "rename"
        rename_dir.mkdir()
        check_lsp_rename(rename_qq, rename_dir, expected_stderr)
        check_extraction(qq, root)
        check_rename_and_rollback(qq, root)
    print("CLI semantic refactoring checks passed")
