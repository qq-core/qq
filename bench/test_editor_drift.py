#!/usr/bin/env python3
"""Exercise editor synchronization against the checkout and isolated release regressions."""

import argparse
import errno
import json
import os
from pathlib import Path
import re
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import sync_editors as sync


def check_launch_options(package):
    # Sublime inherits the Zed launch schema. Zed uses adapter to select the extension.
    # VS Code also lets the user select the underlying debugger with that key.
    debuggers = [d for d in package["contributes"]["debuggers"] if d["type"] == "qq"]
    sync.require(len(debuggers) == 1, "Expected one qq debugger in VS Code")
    code = debuggers[0]["configurationAttributes"]["launch"]["properties"]
    shared = json.loads(sync.read(ROOT / sync.SUBLIME_DEBUG))["launch"]["properties"]
    diff = shared.keys() ^ (code.keys() - {"adapter"})
    sync.require(not diff, f"Debugger launch options differ: {', '.join(sorted(diff))}")

    def constraints(option):
        # Hosts supply their own prompts and defaults, such as ${file} in VS Code.
        return {key: value for key, value in option.items() if key not in ("description", "default")}

    for name, schema in shared.items():
        sync.require(constraints(code[name]) == constraints(schema), f"Debugger launch constraints differ for {name}")


def check_syntax():
    repo = json.loads(sync.read(ROOT / sync.TM))["repository"]
    sublime = sync.read(ROOT / sync.SUBLIME)
    strings = repo["strings"]["patterns"]

    def quote_rule(opener):
        return next((s for s in strings if "begin" in s and re.match(s["begin"], opener)), {})

    # In f"{str.eq(\"}\",\"}\")}", the first closing brace is part of a quoted string.
    for prefix, kind in (("", ""), ("r", ".raw"), ("f", ".interpolated")):
        for delim in ('"', r'\"'):
            opener = prefix + delim
            rule = quote_rule(opener)
            match = re.fullmatch(rule.get("begin", ""), opener)
            end = r"\1" if prefix == "r" else r"\1|$"
            sync.require(rule.get("name") == f"string.quoted.double{kind}.qq" and rule.get("end") == end
                         and not rule.get("applyEndPatternLast") and match and match.groups() == (delim,),
                         f"Check the matching quote delimiter for {opener}")

    raw = quote_rule('r#"')
    sync.require(raw.get("name") == "string.quoted.double.raw.qq" and raw.get("end") == r'"\1'
                 and not raw.get("patterns"), "Check hash-delimited raw string highlighting")
    begin = re.compile(raw["begin"])
    for hashes in ("#", "##", "####"):
        opener = f'r{hashes}"'
        match = begin.fullmatch(opener)
        sync.require(match and match.groups() == (hashes,) and not begin.search("obj." + opener)
                     and not begin.search("other" + opener), f"Check the raw string prefix for {opener}")
    sync.require(all(f"- match: '{raw[key]}'\n" in sublime for key in ("begin", "end")),
                 "Raw string delimiters differ between TextMate and Sublime")
    char = next((s["match"] for s in strings if s.get("name") == "string.quoted.single.qq"), "")
    escapes = re.search(r"^  escapes:\n    - match: '(.+)'$", sublime, re.M)
    for escape in (r"\v", r"\f"):
        sync.require(re.fullmatch(repo["escape"]["match"], escape) and re.fullmatch(char, f"'{escape}'")
                     and escapes and re.fullmatch(escapes[1].replace("''", "'"), escape),
                     f"Missing string or character escape {escape}")

    formats = [p["match"] for s in strings for field in s.get("patterns", []) for p in field.get("patterns", [])
               if p.get("name") == "constant.other.format.qq"]
    spec = re.search(r"^    - match: '([^']+)'\n      scope: constant\.other\.format\.qq$", sublime, re.M)
    sync.require(spec and formats == [spec[1]] and re.match(spec[1], ":.1f}"), "Check format suffix highlighting")

    # pkg starts a declaration in pkg get(), but names the constant in pkg uint=8.
    package = [rule["match"] for rule in repo["visibility"]["patterns"]]
    sync.require(package and all(f"    - match: '{pattern}'\n" in sublime for pattern in package),
                 "Package visibility differs between TextMate and Sublime")
    for text, expected in (("pkg uint=8", False), ("pkg fn(uint) uint", False), ("pkg const []uint", False),
                           ("pkg Value<uint>", False), ("pkg fn get()", True), ("pkg!read()", True),
                           ("x=1; pkg Value<T>.get()", True), ("pkg const LIMIT=8", True)):
        visible = any(re.search(pattern, text) for pattern in [repo["declarations"]["match"], *package])
        sync.require(visible == expected, f"Incorrect package visibility: {text}")

    functions = repo["functions"]["patterns"]
    choices = functions[-1]["captures"]["0"]["patterns"]
    sync.require(choices[0].get("include") == "#builtins" and choices[1].get("name") == "entity.name.function.qq",
                 "TextMate must check builtins before the generic call rule")
    # A callback parameter can look exactly like a package declaration on its own line.
    groups = {p["begin"]: p for p in repo["expression"]["patterns"] if "begin" in p}
    for begin, end in ((r"\(", r"\)"), (r"\{", r"\}")):
        rule = groups.get(begin, {})
        sync.require(rule.get("end") == end and rule.get("patterns") == [{"include": "#expression"}],
                     f"Check nested TextMate expressions after {begin}")
    fields = [rule.get("include") for rule in repo["fields"]["patterns"]]
    sync.require("#fieldTypes" in fields and fields[-1] == "#expression", "Missing TextMate field type checks")
    calls = [re.compile(rule["match"]) for rule in functions]
    for text, expected in ((" (assert)(true)", " (assert)"), (" f(assert)(true)", "f"), (" (x.assert)(true)", None),
                           (" x=keep<Wrap<uint>>(v)", "keep"), (" x=vec.new<par.Shared<sync.Chan<uint>>>()", ".new"),
                           (" x=load <<y>>(n)", None),
                           (" if load < y&&z > (n):", None), (" if load < y // z > (n)", None)):
        found = next((m[0] for p in calls if (m := p.search(text))), None)
        sync.require(found == expected, f"Incorrect call highlight: {text}")


def check_file_types(root):
    # A valid grammar does not help if the editor never selects it for a .qq file.
    tree = json.loads(sync.read(root / sync.TREE / "tree-sitter.json"))["grammars"]
    sync.require(any(g.get("name") == "qq" and g.get("scope") == "source.qq" and "qq" in g.get("file-types", [])
                     for g in tree), "Check Tree-sitter file types")
    config = sync.read(root / "editors/zed/languages/qq/config.toml")
    header = re.split(r"(?m)^[ \t]*\[", config, maxsplit=1)[0]
    for key, value in (("name", '"qq"'), ("grammar", '"qq"'), ("path_suffixes", r'\[\s*"qq"\s*\]')):
        pattern = rf'^[ \t]*{key}[ \t]*=[ \t]*{value}[ \t]*(?:#.*)?$'
        sync.require(re.search(pattern, header, re.M), f"Check Zed file types for {key}")
    syntax = sync.read(root / sync.SUBLIME).split("\ncontexts:", 1)[0].splitlines()
    sync.require("scope: source.qq" in syntax and "file_extensions: [qq]" in syntax, "Check Sublime file types")


def check_sources():
    changed = sync.drift(ROOT)
    sync.require(not changed, f"Run python3 -B tools/sync_editors.py --sync for {', '.join(changed)}")
    package = json.loads(sync.read(ROOT / sync.CODE / "package.json"))
    check_file_types(ROOT)
    check_launch_options(package)
    check_syntax()
    hook = package["scripts"].get("postpackage", "")
    sync.require("bench/test_editor_drift.py --vsix qq.vsix" in hook, "Missing VSIX release check")

    tasks = json.loads(sync.read(ROOT / "editors/zed/languages/qq/tasks.json"))
    for action in ("run", "test"):
        matching = [task for task in tasks if "qq-" + action in task.get("tags", [])]
        sync.require(len(matching) == 1 and matching[0]["command"] == "qq"
                     and matching[0]["args"] == [action, '"$$ZED_FILE"'],
                     f"Zed {action} task must keep a path with spaces in one argument")


def expect_rejection(check, reason):
    try:
        check()
    except (KeyError, ValueError) as exc:
        sync.require(reason in str(exc), f"Unexpected failure for {reason}: {exc}")
    else:
        raise ValueError(f"Missed editor drift: {reason}")


def fixture(root):
    # Copy the inputs only. A generated parser, node_modules and a compiler are unnecessary.
    paths = set(sync.generated(ROOT))
    paths.update((f"{sync.CODE}/package.json", f"{sync.TREE}/grammar.js", sync.DEBUG_SCHEMA))
    paths.update(f"{sync.CODE}/{name}" for name in ("language-configuration.json", "test_package_vsix.py"))
    paths.update(p.relative_to(ROOT) for p in (ROOT / sync.CODE / "syntaxes").glob("*.tmLanguage.json"))
    paths.add("editors/zed/languages/qq/config.toml")
    paths.update(f"selfhost/src/{name}.qq" for name in ("lex", "tok", "tys", "builtin_names"))
    paths.update(p.relative_to(ROOT) for p in (ROOT / sync.TREE / "queries").glob("*.scm"))
    for name in paths:
        (root / name).parent.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / name, root / name)


def change(root, name, old, new):
    path = root / name
    text = sync.read(path)
    sync.require(old in text, f"Missing test input {old!r} in {name}")
    path.write_bytes(text.replace(old, new, 1).encode())


def check_registrations(root, manifest):
    path = root / manifest
    clean = path.read_bytes()
    package = json.loads(clean)
    for key in ("languages", "grammars"):
        package["contributes"][key].reverse()
    path.write_text(json.dumps(package), encoding="utf-8")
    sync.require(not sync.drift(root), "VS Code language registration depends on manifest order")
    for name, key, value, reason in (
        ("qq-js", "filenames", ["main.qq"], "VS Code file types for qq-js"),
        ("qq-js", "firstLine", "^import", "VS Code file types for qq-js"),
        ("qq-js", "filenamePatterns", ["**/*.qq"], "VS Code file types for qq-js"),
        ("qq", "configuration", None, "Register language-configuration.json"),
    ):
        package = json.loads(clean)
        lang = next(lang for lang in package["contributes"]["languages"] if lang["id"] == name)
        if value is None:
            del lang[key]
        else:
            lang[key] = value
        path.write_text(json.dumps(package), encoding="utf-8")
        expect_rejection(lambda: sync.drift(root), reason)
    path.write_bytes(clean)


def check_repairs(root):
    fixture(root)
    original = sync.generated(root)
    tree = sync.TREE
    highlight = f"{tree}/queries/highlights.scm"
    tags = f"{tree}/queries/tags.scm"
    change(root, sync.SUBLIME_DEBUG, '"testLine"', '"oldLine"')
    change(root, tags, '"u16"', '"other"')
    change(root, highlight, '"assert"', '"absent"')
    change(root, sync.TM, "if|elif|else", "if|else")
    change(root, sync.TM, "void|bool|byte|", "byte|")
    change(root, sync.TM, '"#builtins"', '"#hidden"')
    change(root, sync.SUBLIME, "(?!<)", "")
    change(root, sync.SUBLIME, "atomic_cas|", "")
    change(root, sync.SUBLIME, "u16|", "")
    nvim = "editors/nvim/queries/qq/folds.scm"
    zed = "editors/zed/languages/qq/runnables.scm"
    (root / nvim).write_bytes(original[nvim].replace(b"\n", b"\r\n"))
    (root / zed).unlink()
    expected = {nvim, zed, sync.TM, sync.SUBLIME, sync.SUBLIME_DEBUG, highlight, tags}
    for _ in range(2):
        sync.require(set(sync.drift(root)) == expected, "Incomplete or mutating editor drift check")
    sync.require(set(sync.drift(root, sync=True)) == expected, "Unexpected editor files rewritten")
    sync.require(all((root / name).read_bytes() == data for name, data in original.items()), "Lossy editor repair")
    sync.require(not sync.drift(root, sync=True), "Editor sync is not idempotent")

    # Exercise a real version bump, including both lockfile roots and unchanged dependency versions.
    manifest = f"{sync.CODE}/package.json"
    old = json.loads(sync.read(root / manifest))["version"]
    release = old + "-test"
    change(root, manifest, f'"version": "{old}"', f'"version": "{release}"')
    versions = {f"{tree}/package.json", f"{tree}/tree-sitter.json", "editors/zed/extension.toml"}
    locks = {f"{tree}/package-lock.json", f"{sync.CODE}/package-lock.json"}
    sync.require(set(sync.drift(root, sync=True)) == versions | locks, "Incomplete editor version bump")
    for name in locks:
        updated = json.loads(sync.read(root / name))
        sync.require(updated["version"] == updated["packages"][""]["version"] == release, f"Stale root in {name}")
        updated["version"] = updated["packages"][""]["version"] = old
        sync.require(updated == json.loads(original[name]), f"Dependency changed in {name}")
    sync.require(not sync.drift(root), "Stale manifest after version bump")
    check_registrations(root, manifest)

    # A matching string can sit in the wrong table, a comment or a disconnected rule.
    cases = [
        (manifest, '"scopeName": "source.qq"', '"scopeName": "source.qq-js"', "TextMate scope"),
        (manifest, "qq-js.tmLanguage.json", "qq-py.tmLanguage.json", "TextMate path"),
        (manifest, '"language": "qq-py"', '"language": "qq-js"', "one TextMate grammar"),
        (sync.SUBLIME, r"\b(?:{{control}})\b", r"\b(?:{{control}})\b(?=:)", "Sublime control word boundaries"),
        (f"{tree}/tree-sitter.json", '"metadata":', '"options":', "Missing editor version"),
        (f"{tree}/package.json", f'"version": "{release}"', f'"info": {{"version": "{release}"}}',
         "Missing editor version"),
        ("editors/zed/extension.toml", "version =", "[other]\nversion =", "top-level version"),
        ("selfhost/src/tys.qq", "builtin_names.lookup(nm)", "0", "builtin_id lookup"),
        ("selfhost/src/builtin_names.qq", "BI_ASSERT", "0 // BI_ASSERT", "lookup table"),
        (sync.TM, '"#keywords"', '"#hidden"', "TextMate syntax rules"),
        (sync.TM, '"applyEndPatternLast": 1', '"applyEndPatternLast": 0', "match effects"),
        (sync.TM, r'"begin": "\\buses\\b"', r'"begin": "\\bother\\b"', "match effects"),
        (sync.SUBLIME, "    - include: names", "    # - include: names", "Sublime names"),
        (sync.SUBLIME, "{{builtin}}", "{{missing}}", "grouped Sublime builtin"),
        (sync.SUBLIME, "2: support.function.builtin.qq", "2: variable.function.qq", "grouped Sublime builtin"),
        (sync.SUBLIME, "{{builtin}}){{call}}", "{{missing}}){{call}}", "Sublime must check builtins"),
        (highlight, '  "packed"', '  ; "packed"', "packed"),
        (highlight, "(#any-of? @function.builtin", "; (#any-of? @function.builtin", "active predicate"),
        (tags, "(#not-any-of? @name", "; (#not-any-of? @name", "active predicate"),
        (f"{tree}/grammar.js", "'packed'", "'packed', 'unknown'", "unknown"),
    ]
    for name, old, new, reason in cases:
        before = (root / name).read_bytes()
        change(root, name, old, new)
        expect_rejection(lambda: sync.drift(root), reason)
        (root / name).write_bytes(before)

    zed = "editors/zed/languages/qq/config.toml"
    change(root, zed, 'path_suffixes = ["qq"]', 'path_suffixes = [".qq"]')
    expect_rejection(lambda: check_file_types(root), "Zed file types")
    (root / zed).write_bytes((ROOT / zed).read_bytes())

    # Both lists can be up to date while the generic rule shadows every builtin.
    syntax = root / sync.SUBLIME
    generic = "    - match: '\\b{{id}}{{call}}'\n      scope: variable.function.qq\n"
    marker = "    - match: '\\b(?x:{{builtin}}){{call}}'"
    reordered = sync.read(syntax).replace(generic, "").replace(marker, generic + marker)
    syntax.write_bytes(reordered.encode())
    expect_rejection(lambda: sync.drift(root), "Sublime must check builtins")
    syntax.write_bytes(original[sync.SUBLIME])

    # A comment or blank line inside a lookup must not truncate its table.
    change(root, f"{tree}/grammar.js", "name: 'qq',", "name: 'qq', // 'ignored'")
    sources = ("selfhost/src/lex.qq", "selfhost/src/tok.qq")
    table = next(name for name in sources if ",TK_IMPORT," in sync.read(root / name))
    change(root, table, ",TK_IMPORT,", ",TK_IMPORT, // import\n ")
    header = "scalar_by_name(nm str) uint:\n"
    change(root, "selfhost/src/tys.qq", header, header + ' // nm == "ignored"\n\n')
    sync.require(not sync.drift(root), "Compiler table layout changed the syntax definitions")

    # Adding aliases to an existing builtin leaves its ID and old spelling unchanged.
    change(root, "selfhost/src/builtin_names.qq", '"assert"', '"assert" || nm in "affirm","attest"')
    expected = {sync.TM, sync.SUBLIME, highlight} | {f"{folder}/highlights.scm" for folder in sync.QUERIES}
    sync.require(set(sync.drift(root, sync=True)) == expected, "Builtin changes failed to reach all syntax definitions")
    for name in expected:
        text = sync.read(root / name)
        sync.require(all(word in text for word in ("assert", "affirm", "attest")), f"Incomplete builtin list in {name}")
    change(root, f"{tree}/grammar.js", "'iface'", "'other'")
    expect_rejection(lambda: sync.drift(root, sync=True), "iface")
    # Change a slot in the active table, keeping the token declaration intact.
    change(root, table, ",TK_IMPORT,", ",TK_OTHER,")
    expect_rejection(lambda: sync.drift(root), "Keyword tables disagree")


def try_link(create, *args, **kwargs):
    try:
        create(*args, **kwargs)
    except OSError as exc:
        # Some filesystems lack links. Windows can require developer mode for symbolic links.
        if exc.errno in (errno.ENOTSUP, errno.ENOSYS, errno.EPERM) or getattr(exc, "winerror", None) == 1314:
            return False
        raise
    return True


def check_copies(directory):
    root = directory / "linked"
    fixture(root)
    source = root / sync.TREE / "queries/folds.scm"
    target = root / "editors/nvim/queries/qq/folds.scm"
    earlier = root / "editors/zed/languages/qq/outline.scm"

    def no_repair(reason):
        earlier.unlink()
        expect_rejection(lambda: sync.drift(root, sync=True), reason)
        sync.require(not earlier.exists(), "Partial editor sync")
        shutil.copyfile(source.with_name(earlier.name), earlier)

    extra = earlier.with_name("folds.scm")
    extra.write_bytes(b"(source_file) @fold\n")
    expect_rejection(lambda: sync.drift(root), "Unlisted editor query")
    no_repair("Unlisted editor query")
    extra.unlink()

    target.unlink()
    target.mkdir()
    no_repair("regular file")
    target.rmdir()
    if try_link(os.link, source, target):
        expect_rejection(lambda: sync.drift(root), "hard link")
        target.unlink()
    other = directory / target.name
    shutil.copyfile(source, other)
    if try_link(os.link, other, target):
        sync.require(not sync.drift(root, sync=True), "Unchanged staging copies should pass")
        other.write_bytes(b"old")
        no_repair("hard link")
        sync.require(other.read_bytes() == b"old", "Rewrote another checkout")
        target.unlink()

    if try_link(target.symlink_to, source):
        expect_rejection(lambda: sync.drift(root), "symbolic link")
        target.unlink()
    source.rename(target)
    if try_link(source.symlink_to, target):
        expect_rejection(lambda: sync.drift(root), "symbolic link")
        source.unlink()
    shutil.copyfile(target, source)

    outside = directory / "other"
    target.parent.rename(outside)
    if try_link(target.parent.symlink_to, outside, target_is_directory=True):
        stale = outside / target.name
        stale.write_bytes(b"old")
        no_repair("symbolic link")
        sync.require(stale.read_bytes() == b"old", "Rewrote a linked directory")


def check_archive(archive, directory):
    sync.check_vsix(ROOT, archive)
    with ZipFile(archive) as source:
        files = {name: source.read(name) for name in source.namelist()}

    # Change one entry at a time so a missing asset cannot mask a different regression.
    def reject(name, replacement, reason):
        bad = directory / "broken.vsix"
        with ZipFile(bad, "w") as out:
            for item, data in files.items():
                if item == name:
                    data = replacement
                if data is not None:
                    out.writestr(item, data)
        expect_rejection(lambda: sync.check_vsix(ROOT, bad), reason)

    for name in ("[Content_Types].xml", "extension.vsixmanifest", "extension/package.json",
                 "extension/README.md", "extension/LICENSE.txt", "extension/language-configuration.json",
                 "extension/syntaxes/qq-go.tmLanguage.json",
                 "extension/qq_debug.py", "extension/qq_lldb.py", "extension/qq_gdb.py"):
        reject(name, None, name)
    icon = "extension/media/icon.png"
    reject(icon, None, "256")
    reject(icon, files[icon] + b"\0", "Stale VSIX file")
    reject("extension/qq_debug.py", b"# older version\n", "Stale VSIX file")
    entry = Path(json.loads(files["extension/package.json"])["main"]).as_posix()
    reject("extension/" + entry, None, entry)
    reject("extension/" + entry, b"x", "Invalid VSIX file")
    reject("extension/dist/reader/app.wasm", b"", "Empty VSIX file")
    reject("extension/dist/reader/app.wasm", b"x", "Invalid VSIX file")
    reject("[Content_Types].xml", b"<Types/>", "Incomplete VSIX content types")
    reject("extension/LICENSE.txt", b"old", "Stale VSIX license")
    notice = "extension/node_modules/vscode-languageclient/License.txt"
    reject(notice, None, "Missing VSIX dependency license")
    reject(notice, b" ", "Empty VSIX dependency license")
    if (ROOT / sync.CODE / notice.removeprefix("extension/")).is_file():
        reject(notice, b"old", "Stale VSIX dependency license")
    manifest = files["extension.vsixmanifest"].replace(b"Microsoft.VisualStudio.Services.Content.Details", b"Missing")
    reject("extension.vsixmanifest", manifest, "Missing VSIX README asset")
    reject("extension/README.md", b" ", "Empty VSIX README")
    reject("extension/README.md", files["extension/README.md"] + b"old instructions", "Stale VSIX README")
    reject("extension/README.md", b"[debugger setup](../../docs/debugging.md)", "Unresolved VSIX README link")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vsix", type=Path, help="verify the built VSIX and exercise archive regressions")
    args = parser.parse_args()
    try:
        check_sources()
        with tempfile.TemporaryDirectory() as directory:
            check_repairs(Path(directory))
            check_copies(Path(directory))
            if args.vsix:
                check_archive(args.vsix, Path(directory))
    except (ValueError, KeyError, OSError, BadZipFile, ET.ParseError, OverflowError) as exc:
        raise SystemExit(f"Editor drift check failed: {exc}") from exc
    print("Editor drift checks passed" + (" including the packaged VSIX" if args.vsix else ""))


if __name__ == "__main__":
    main()
