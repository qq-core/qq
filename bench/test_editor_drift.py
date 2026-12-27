#!/usr/bin/env python3
"""Exercise editor synchronization against the checkout and isolated release regressions."""

import argparse
import json
from pathlib import Path
import shutil
import sys
import tempfile
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))
from tools import sync_editors as sync


def check_sources():
    changed = sync.drift(ROOT)
    sync.require(not changed, f"Run python3 -B tools/sync_editors.py --sync for {', '.join(changed)}")
    package = json.loads(sync.read(ROOT / sync.CODE / "package.json"))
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
    paths.update((f"{sync.CODE}/package.json", f"{sync.TREE}/grammar.js"))
    paths.update(f"selfhost/src/{name}.qq" for name in ("lex", "tys", "builtin_names"))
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
    change(root, tags, '"u16"', '"other"')
    change(root, highlight, '"assert"', '"absent"')
    change(root, sync.TM, "if|elif|else", "if|else")
    change(root, sync.SUBLIME, "atomic_cas|", "")
    change(root, sync.SUBLIME, "u16|", "")
    nvim = "editors/nvim/queries/qq/folds.scm"
    zed = "editors/zed/languages/qq/runnables.scm"
    (root / nvim).write_bytes(original[nvim].replace(b"\n", b"\r\n"))
    (root / zed).unlink()
    expected = {nvim, zed, sync.TM, sync.SUBLIME, highlight, tags}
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

    # A spelling in a comment or in a disconnected rule cannot color a token.
    cases = [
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

    # Changing the compiler alone must invalidate each syntax, including both query consumers.
    change(root, "selfhost/src/builtin_names.qq", '"assert"', '"expect"')
    expected = {sync.TM, sync.SUBLIME, highlight} | {f"{folder}/highlights.scm" for folder in sync.QUERIES}
    sync.require(set(sync.drift(root)) == expected, "Builtin changes failed to reach all syntax definitions")
    change(root, f"{tree}/grammar.js", "'packed'", "'other'")
    expect_rejection(lambda: sync.drift(root, sync=True), "packed")
    change(root, "selfhost/src/lex.qq", "TK_IMPORT", "TK_OTHER")
    expect_rejection(lambda: sync.drift(root), "Keyword tables disagree")


def check_archive(archive, directory):
    sync.check_vsix(ROOT, archive)
    # Check the packaged files themselves. A present but outdated icon must fail too.
    bad = directory / "broken.vsix"
    icon = "extension/media/icon.png"
    with ZipFile(archive) as source:
        for name, reason in (("extension.vsixmanifest", "vsixmanifest"), ("extension/package.json", "package.json"),
                             (icon, "256"), (None, "Stale VSIX file")):
            with ZipFile(bad, "w") as out:
                for item in source.namelist():
                    if item == name or not (item.startswith("extension/media/") or item in {
                        "extension.vsixmanifest", "extension/package.json", "extension/syntaxes/qq.tmLanguage.json"
                    }):
                        continue
                    data = source.read(item)
                    if name is None and item == icon:
                        data += b"\0"
                    out.writestr(item, data)
            expect_rejection(lambda: sync.check_vsix(ROOT, bad), reason)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--vsix", type=Path, help="verify the built VSIX and exercise archive regressions")
    args = parser.parse_args()
    try:
        check_sources()
        with tempfile.TemporaryDirectory() as directory:
            check_repairs(Path(directory))
            if args.vsix:
                check_archive(args.vsix, Path(directory))
    except (ValueError, KeyError, OSError, BadZipFile, ET.ParseError, OverflowError) as exc:
        raise SystemExit(f"Editor drift check failed: {exc}") from exc
    print("Editor drift checks passed" + (" including the packaged VSIX" if args.vsix else ""))


if __name__ == "__main__":
    main()
