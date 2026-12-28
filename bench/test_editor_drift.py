#!/usr/bin/env python3
"""Exercise editor synchronization against the checkout and isolated release regressions."""

import argparse
import errno
import json
import os
from pathlib import Path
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


def check_sources():
    changed = sync.drift(ROOT)
    sync.require(not changed, f"Run python3 -B tools/sync_editors.py --sync for {', '.join(changed)}")
    package = json.loads(sync.read(ROOT / sync.CODE / "package.json"))
    check_launch_options(package)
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

    # A matching string can sit in the wrong table, a comment or a disconnected rule.
    cases = [
        (f"{tree}/tree-sitter.json", '"metadata":', '"options":', "Missing editor version"),
        (f"{tree}/package.json", f'"version": "{release}"', f'"info": {{"version": "{release}"}}',
         "Missing editor version"),
        ("editors/zed/extension.toml", "version =", "[other]\nversion =", "top-level version"),
        ("selfhost/src/tys.qq", "builtin_names.lookup(nm)", "0", "builtin_id lookup"),
        ("selfhost/src/builtin_names.qq", "BI_ASSERT", "0 // BI_ASSERT", "lookup table"),
        (sync.TM, '"#keywords"', '"#hidden"', "TextMate syntax rules"),
        (sync.TM, '"#builtins"', '"#hidden"', "before the generic call"),
        (sync.SUBLIME, "    - include: names", "    # - include: names", "Sublime names"),
        (sync.SUBLIME, "{{builtin}}", "{{missing}}", "Unused Sublime"),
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

    # Both lists can be up to date while the generic rule shadows every builtin.
    syntax = root / sync.SUBLIME
    generic = "    - match: '\\b{{id}}{{call}}'\n      scope: variable.function.qq\n"
    marker = "    - match: '\\b(?x:{{builtin}}){{call}}'"
    reordered = sync.read(syntax).replace(generic, "").replace(marker, generic + marker)
    syntax.write_bytes(reordered.encode())
    expect_rejection(lambda: sync.drift(root), "Sublime must check builtins")
    syntax.write_bytes(original[sync.SUBLIME])

    # A comment or blank line inside a lookup must not truncate its table.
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
    change(root, f"{tree}/grammar.js", "'packed'", "'other'")
    expect_rejection(lambda: sync.drift(root, sync=True), "packed")
    # Change a slot in the active table, keeping the token declaration intact.
    for name in ("selfhost/src/lex.qq", "selfhost/src/tok.qq"):
        if ",TK_IMPORT," in sync.read(root / name):
            change(root, name, ",TK_IMPORT,", ",TK_OTHER,")
            break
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
