#!/usr/bin/env python3
"""Check editor release inputs, or refresh generated lists, versions and query copies."""

import argparse
import json
from pathlib import Path
import posixpath
import re
import runpy
import stat
import sys
import textwrap
from urllib.parse import unquote, urlsplit
import xml.etree.ElementTree as ET
from zipfile import BadZipFile, ZipFile

ROOT = Path(__file__).resolve().parents[1]
TREE = "editors/tree-sitter-qq"
CODE = "editors/vscode"
TM = f"{CODE}/syntaxes/qq.tmLanguage.json"
SUBLIME = "editors/sublime/qq.sublime-syntax"
DEBUG_SCHEMA = "editors/zed/debug_adapter_schemas/qq.json"
SUBLIME_DEBUG = "editors/sublime/qq-debug.json"
QUERIES = {
    "editors/zed/languages/qq": "highlights indents brackets outline runnables",
    "editors/nvim/queries/qq": "highlights indents folds locals textobjects",
}


def require(ok, message):
    if not ok:
        raise ValueError(message)


def replace(text, pattern, value, label):
    result, count = re.subn(pattern, lambda _: value, text, flags=re.MULTILINE)
    require(count == 1, f"Expected one {label}, found {count}")
    return result


def read(path):
    require(path.is_file(), f"Expected a regular file: {path}")
    return path.read_bytes().decode("utf-8")


def keywords(root):
    """Follow the lexer lookup. The word and token must agree at each slot, including holes."""
    lexer = read(root / "selfhost/src/lex.qq")
    # Local constants and shared token tables use the same indexed lookup.
    lookup = re.findall(r"^\s*if (\w+)\.ptr\[(\w+)\]\s*==\s*\w+:\s*\w+\s*=\s*(\w+)\.ptr\[\2\] as uint\b", lexer, re.M)
    require(len(lookup) == 1, "Check keyword lookup in lex.qq")
    words_name, _, kinds_name = lookup[0]
    source = lexer + "\n" + read(root / "selfhost/src/tok.qq")

    def table(name):
        matches = re.findall(rf"^(?:pkg )?const {name}\s+\w+\[(\d+)\]\s*=\s*\[([^]]+)\]", source, re.M)
        require(len(matches) == 1, f"Expected one keyword table {name} in lex.qq or tok.qq")
        size, body = matches[0]
        entries = [v.strip() for v in body.strip().rstrip(",").split(",")]
        require(len(entries) == int(size), f"Incorrect keyword table length for {name}")
        return entries

    words, tokens = table(words_name), table(kinds_name)
    require(len(words) == len(tokens), "Keyword tables have different lengths")
    result = set()
    for i, (packed, token) in enumerate(zip(words, tokens)):
        word = int(packed, 0).to_bytes(8, "little").lstrip(b"\0").decode("ascii")
        require(token == ("TK_" + word.upper() if word else "0"), f"Keyword tables disagree at slot {i}")
        if word:
            require(word not in result, f"Duplicate keyword {word}")
            result.add(word)
    return result


def ordered(words, preferred):
    """Keep related names together. Include new compiler names even without an ordering hint."""
    first = preferred.split()
    return [w for w in first if w in words] + sorted(set(words).difference(first))


def vocabulary(root):
    source = read(root / "selfhost/src/tys.qq")

    def body(name, module=source):
        module = re.sub(r"//[^\n]*", "", module)
        match = re.search(rf"^(?:pkg )?{name}\(nm str\) uint:\n((?:[ \t][^\n]*(?:\n|$)|\n)+)", module, re.M)
        require(match, f"Cannot read the compiler's {name} table")
        return match[1]

    def names(table):
        # Read comparisons and membership lists. Reject unrecognized spellings before writing a partial list.
        word = r'"[A-Za-z_][A-Za-z0-9_]*"'
        tests = re.findall(rf'\bnm\b\s*(?:==\s*{word}|in\s+{word}(?:\s*,\s*{word})*)', table)
        values = re.findall(r'"(\w+)"', " ".join(tests))
        require(values and table.count('"') == 2 * len(values), "Check compiler name comparisons")
        require(len(values) == len(set(values)), "Expected unique compiler spellings")
        return values

    require(re.search(r"^builtin_id\(nm str\) uint:\s*builtin_names\.lookup\(nm\)\s*$", source, re.M),
            "Check the builtin_id lookup in tys.qq")
    lookup = body("lookup", read(root / "selfhost/src/builtin_names.qq"))
    builtins = names(lookup)
    # BI_CAST is internal. The remaining IDs have a callable spelling.
    ids = set(re.findall(r"\bBI_[A-Z0-9_]+", lookup))
    public = set(re.findall(r"\b(BI_[A-Z0-9_]+)\s*=\s*\d+", source)) - {"BI_COUNT", "BI_CAST"}
    require(ids == public and len(builtins) >= len(ids), "Check the lookup table in builtin_names.qq")
    scalar = body("scalar_by_name")
    small = re.findall(r"b\s*==\s*'([ui])':\s*T_([UI]8)\b", scalar)
    require("nm[1] != '8'" in scalar and len(small) == 2, "Check two-letter types in scalar_by_name")
    require({(prefix, kind) for prefix, kind in small} == {("u", "U8"), ("i", "I8")},
            "Check two-letter type mappings in scalar_by_name")
    types = names(scalar) + [kind.lower() for _, kind in small]
    reserved = keywords(root)
    control = "if elif else while for in match return fail catch break continue defer trust".split()
    literals = "true false none".split()
    require(set(control + literals) <= reserved, "Check keyword classifications against lex.qq")
    declarations = reserved.difference(control + literals)
    groups = {
        "control": control,
        "literal": literals,
        "declaration": ordered(declarations, "struct packed enum iface type const mut fn extern import pub uses "
                                             "test as"),
        "primitive": ordered(types, "void bool byte half word uint int usize isize "
                                    "u8 u16 u32 u64 i8 i16 i32 i64 f32 f64 str bytes"),
        "builtin": builtins,
        "effect": ordered(names(body("eff_bit")), "alloc mem io net mmio panic trap sync state div"),
    }
    return reserved, groups


def query_code(text):
    # Semicolons inside quoted anonymous tokens are part of the query.
    return re.sub(r'("(?:\\.|[^"\\])*")|;[^\n]*', r'\1', text)


def predicate(text, prefix, words):
    require(query_code(text).count(prefix) == 1, f"Expected one active predicate: {prefix}")
    names = " ".join(f'"{name}"' for name in words)
    lines = textwrap.fill(names, 112, initial_indent="    ", subsequent_indent="    ")
    return replace(text, re.escape(prefix) + r"[^)]*\)", prefix + "\n" + lines + ")", prefix)


def tree_sitter(root, reserved, groups):
    grammar = read(root / TREE / "grammar.js")
    grammar = re.sub(r"(?m)^[ \t]*//[^\n]*", "", grammar)
    words = set(re.findall(r"(?<!field\()'([a-z][a-z0-9_]*)'", grammar))
    contextual = set("pkg req ens inv arena use with move let".split())
    expected = reserved | contextual | set(groups["effect"]) | {"qq"}
    require(words == expected, f"Tree-sitter grammar keyword drift: {sorted(expected ^ words)}")
    effects = re.search(r"^ +effect: .*?choice\(([^)]+)\)", grammar, re.M)
    require(effects and set(re.findall(r"'(\w+)'", effects[1])) == set(groups["effect"]),
            "Update the Tree-sitter effect rule for eff_bit in tys.qq")

    text = read(root / TREE / "queries/highlights.scm")
    active = query_code(text)
    keyword_groups = re.findall(r'\[([^][]+)\] @keyword\b', active)
    tokens = set(re.findall(r'"(\w+)"', " ".join(keyword_groups)))
    tokens.update(re.findall(r'keyword: "(\w+)" @keyword\b', active))
    # The grammar groups literals into named nodes. Casts use an operator capture.
    for node, expected in (("boolean", {"true", "false"}), ("none", {"none"})):
        rule = re.search(rf"^ +{node}: (.+)$", grammar, re.M)
        require(rule and set(re.findall(r"'(\w+)'", rule[1])) == expected and
                f"({node}) @constant.builtin" in active, f"Check Tree-sitter {node} capture")
        tokens.update(expected)
    require(re.search(r'\[[^][]*"as"[^][]*\] @operator', active), "Check Tree-sitter as capture")
    tokens.add("as")
    require(tokens == reserved | contextual, f"Tree-sitter keyword drift: {sorted(tokens ^ (reserved | contextual))}")
    for capture, group in (("function", "builtin"), ("type", "primitive")):
        require(f"(identifier) @{capture}.builtin" in active, f"Missing {capture} builtin capture")
        text = predicate(text, f"(#any-of? @{capture}.builtin", groups[group])

    tags = read(root / TREE / "queries/tags.scm")
    return text, predicate(tags, "(#not-any-of? @name", groups["primitive"])


def chunks(words, limit):
    row = []
    for word in words:
        if row and len("|".join(row + [word])) > limit:
            yield "|".join(row)
            row = []
        row.append(word)
    yield "|".join(row)


def sublime(text, groups):
    active = re.sub(r"(?m)^[ \t]*#[^\n]*", "", text)
    main = re.search(r"^  main:\n((?:    .+\n)+)", active, re.M)
    require(main and "    - include: names\n" in main[1], "Missing Sublime names in main")
    rules = re.search(r"^  names:\n((?:    .+\n)+)", active, re.M)
    require(rules, "Missing Sublime names context")
    for name, values in groups.items():
        if name == "builtin":
            # Extended mode ignores the line breaks between alternatives.
            rows = "|\n    ".join(chunks(values, 111))
            text = replace(text, r"^  builtin: \|-\n(?:    .+\n)+", "  builtin: |-\n    " + rows + "\n", name)
        else:
            text = replace(text, rf"^  {name}: '[^'\n]*'$", f"  {name}: '{'|'.join(values)}'", name)
        require("{{" + name + "}}" in rules[1], f"Unused Sublime syntax variable {name}")

    # A generic call matches every builtin name. Sublime picks the first rule at the same offset.
    calls = re.findall(r"^    - match: '([^']+\{\{call\}\})'\n      scope: (\S+)$", rules[1], re.M)
    require(calls == [(r"\b(?x:{{builtin}}){{call}}", "support.function.builtin.qq"),
                      (r"\b{{id}}{{call}}", "variable.function.qq")],
            "Sublime must check builtins before the generic call rule")
    return text


def textmate(text, groups):
    data = json.loads(text)
    repo = data["repository"]
    includes = [p.get("include") for p in data["patterns"]]
    required = ["#comments", "#strings", "#declarations", "#effects", "#keywords", "#types", "#functions"]
    require([key for key in includes if key in required] == required, "Missing or reordered TextMate syntax rules")
    functions = repo["functions"]["patterns"]
    require(functions[-2].get("include") == "#builtins" and functions[-1].get("name") == "entity.name.function.qq",
            "TextMate must check builtins before the generic call rule")
    scopes = {
        "keyword.control.qq": groups["control"],
        "keyword.declaration.qq": groups["declaration"],
        "constant.language.qq": groups["literal"],
        "storage.type.primitive.qq": groups["primitive"],
        "storage.modifier.effect.qq": groups["effect"],
    }
    for scope, values in scopes.items():
        group = {"storage.type.primitive.qq": "types", "storage.modifier.effect.qq": "effects"}.get(scope, "keywords")
        patterns = repo[group]["patterns"]
        old = [p["match"] for p in patterns if p.get("name") == scope and p.get("match", "").startswith(r"\b(")]
        require(len(old) == 1, f"Cannot identify the TextMate {scope} pattern")
        match = json.dumps(r"\b(" + "|".join(values) + r")\b")
        text = replace(text, re.escape(json.dumps(old[0])), match, scope)
    patterns = []
    for row in chunks(groups["builtin"], 60):
        patterns.append({"name": "support.function.builtin.qq", "match": rf"\b(?:{row})(?=\s*(?:<[^>]*>)?\s*\()"})
    block = textwrap.indent(json.dumps({"patterns": patterns}, indent=2), "    ").lstrip()
    text = replace(text, r'^    "builtins": \{\n[\s\S]*?^    \},', '    "builtins": ' + block + ",", "builtins")
    json.loads(text)
    return text


def sublime_debug(root):
    # Sublime's Debugger selects the schema by request and supplies its own request field.
    schema = json.loads(read(root / DEBUG_SCHEMA))
    schema.pop("$schema", None)
    request = schema["properties"].pop("request")["const"]
    require(request == "launch" and "program" in schema["required"], "Expected a qq launch schema")
    schema["required"].remove("request")
    return (json.dumps({request: schema}, indent=2) + "\n").encode()


def generated(root):
    reserved, groups = vocabulary(root)
    expected = {SUBLIME_DEBUG: sublime_debug(root)}
    highlights, tags = tree_sitter(root, reserved, groups)
    expected[f"{TREE}/queries/tags.scm"] = tags.encode()
    expected[f"{TREE}/queries/highlights.scm"] = highlights.encode()
    for folder, queries in QUERIES.items():
        names = [f"{name}.scm" for name in queries.split()]
        for path in (root / folder).glob("*.scm"):
            require(path.name in names, f"Unlisted editor query: {folder}/{path.name}. Update QUERIES or remove it.")
        for name in names:
            path = f"{TREE}/queries/{name}"
            data = expected[path] if path in expected else (root / path).read_bytes()
            require(data.strip(), f"Empty query: {path}")
            expected[f"{folder}/{name}"] = data
    expected[TM] = textmate(read(root / TM), groups).encode()
    expected[SUBLIME] = sublime(read(root / SUBLIME), groups).encode()

    # Editor packages have their own release cycle. The VSIX owns the editor version.
    package = json.loads(read(root / CODE / "package.json"))
    version = package["version"]
    require(re.fullmatch(r"\d+\.\d+\.\d+(?:-[\w.-]+)?", version), f"Invalid editor version: {version}")
    for base in (TREE, CODE):
        path = base + "/package-lock.json"
        lock = json.loads(read(root / path))
        lock["version"] = lock["packages"][""]["version"] = version
        expected[path] = (json.dumps(lock, indent=2, ensure_ascii=False) + "\n").encode()
    for name in ("package.json", "tree-sitter.json"):
        path = f"{TREE}/{name}"
        text = read(root / path)
        data = json.loads(text)
        section = data.get("metadata") if name == "tree-sitter.json" else data
        require(isinstance(section, dict) and "version" in section, f"Missing editor version in {path}")
        target = f'"version": "{version}"'
        expected[path] = replace(text, r'"version": "[^"]*"', target, path).encode()
    path = "editors/zed/extension.toml"
    text = read(root / path)
    # A version inside a grammar or language server table does not version the extension.
    header = re.split(r"(?m)^[ \t]*\[", text, maxsplit=1)[0]
    updated = replace(header, r'^version = "[^"]*"$', f'version = "{version}"', f"top-level version in {path}")
    expected[path] = (updated + text[len(header):]).encode()
    return expected


def check_guide(code, archive, assets):
    name = "extension/README.md"
    require(("Microsoft.VisualStudio.Services.Content.Details", name) in assets, "Missing VSIX README asset")
    data = archive.read(name)
    guide = data.decode("utf-8")
    require(guide.strip(), "Empty VSIX README")
    # The packaged guide cannot resolve checkout links above the extension directory.
    prose = re.sub(r"(?ms)^```.*?^```|`[^`\n]+`", "", guide)
    for target in re.findall(r"(?:\[[^\]\n]*\]\(\s*|^\[[^\]\n]+\]:\s*)<?([^\s)>]+)", prose, re.M):
        link = urlsplit(target)
        if link.scheme or link.netloc or not link.path:
            continue
        path = posixpath.normpath(posixpath.join("extension", unquote(link.path)))
        require(path.startswith("extension/") and path in archive.namelist(), f"Unresolved VSIX README link: {target}")
    packaged_readme = runpy.run_path(str(code / "package_vsix.py"))["packaged_readme"]
    require(data == packaged_readme((code / "README.md").read_bytes()), "Stale VSIX README")


def check_notices(code, archive):
    # The extension bundles its JavaScript, but ships license files from node_modules.
    # A clean checkout can check coverage using the lockfile without installing npm packages.
    packages = json.loads(read(code / "package-lock.json"))["packages"]
    notices = {name.removeprefix("extension/"): archive.read(name)
               for name in archive.namelist() if name.startswith("extension/node_modules/")
               and posixpath.basename(name).lower().startswith("license")}
    for path, data in notices.items():
        require(data.strip(), f"Empty VSIX dependency license: {path}")
    covered = {posixpath.dirname(path) for path in notices}
    for path, package in packages.items():
        if path and not package.get("optional"):
            require(path in covered, f"Missing VSIX dependency license: {path}")

    # At package time also compare nested notices from bundled dependencies.
    for local in (code / "node_modules").rglob("[Ll]*"):
        if local.name.lower().startswith("license") and local.is_file():
            name = local.relative_to(code).as_posix()
            require(notices.get(name) == local.read_bytes(), f"Stale VSIX dependency license: {name}")


def check_contents(root, archive, manifest, assets, package):
    types = ET.fromstring(archive.read("[Content_Types].xml"))
    declared = {item.get("Extension", "").lstrip(".")
                for item in types.findall("{*}Default") if item.get("ContentType")}
    require({"vsixmanifest", "json", "png", "svg", "js", "wasm"} <= declared, "Incomplete VSIX content types")
    license_path = "extension/LICENSE.txt"
    require(manifest.findtext("./{*}Metadata/{*}License") == license_path
            and ("Microsoft.VisualStudio.Services.Content.License", license_path) in assets,
            "Missing VSIX license asset")
    require(archive.read(license_path) == (root / "LICENSE").read_bytes(), "Stale VSIX license")
    check_guide(root / CODE, archive, assets)
    check_notices(root / CODE, archive)

    # A release build has local output to compare. A source checkout can still verify the packaged runtime.
    entry = Path(package["main"]).as_posix()
    for path in (entry, "dist/reader/app.wasm"):
        data = archive.read("extension/" + path)
        require(data, f"Empty VSIX file: {path}")
        valid = b"vscode" in data if path == entry else data.startswith(b"\0asm\x01\0\0\0")
        require(valid, f"Invalid VSIX file: {path}")
        local = root / CODE / path
        if local.is_file():
            require(data == local.read_bytes(), f"Stale VSIX file: {path}")


def check_vsix(root, archive):
    """Check the packaged bytes as well as the links from the VSIX to its contents."""
    code = root / CODE
    package = json.loads(read(code / "package.json"))
    with ZipFile(archive) as z:
        files = z.namelist()
        require(len(files) == len(set(files)), "Duplicate VSIX file")
        manifest = ET.fromstring(z.read("extension.vsixmanifest"))
        identity = manifest.find("./{*}Metadata/{*}Identity")
        require(identity is not None, "Missing VSIX identity")
        for field, key in (("Id", "name"), ("Publisher", "publisher"), ("Version", "version")):
            require(identity.get(field) == package[key], f"VSIX {field} differs from package.json")
        assets = {(a.get("Type"), a.get("Path")) for a in manifest.findall("./{*}Assets/{*}Asset")}
        require(("Microsoft.VisualStudio.Code.Manifest", "extension/package.json") in assets,
                "Missing VSIX package manifest asset")
        check_contents(root, z, manifest, assets, package)
        check_icons = runpy.run_path(str(code / "test_package_vsix.py"))["check_icons"]
        problems = check_icons(z, package, manifest)
        require(not problems, ", ".join(problems))
        paths = {"package.json", "media/icon.png", "qq_debug.py", "qq_lldb.py", "qq_gdb.py"}
        contributions = package["contributes"]
        grammars = {item["language"]: item["path"] for item in contributions["grammars"]}
        require(Path(grammars["qq"]) == Path(TM).relative_to(CODE), "Missing qq TextMate registration")
        paths.update(grammars.values())
        for lang in contributions["languages"]:
            if "configuration" in lang:
                paths.add(lang["configuration"])
            paths.update(lang["icon"][k] for k in ("dark", "light"))
        for theme in contributions["iconThemes"]:
            path = Path(theme["path"])
            paths.add(path)
            data = json.loads(read(code / path))
            for item in data["iconDefinitions"].values():
                paths.add(path.parent / item["iconPath"])
        for path in paths:
            name = Path(path).as_posix()
            require(z.read("extension/" + name) == (code / path).read_bytes(), f"Stale VSIX file: {name}")


def drift(root, sync=False):
    root = root.resolve()
    linked = {}

    def check_path(path):
        name = path.relative_to(root)
        try:
            resolved = path.resolve()
        except RuntimeError as exc:  # Symbolic link loop on Python before 3.13.
            raise ValueError(f"Cannot resolve symbolic link: {name}") from exc
        require(resolved == path, f"Replace the symbolic link with a plain file or directory: {name}")
        try:
            info = path.stat()
        except FileNotFoundError:
            return None
        require(stat.S_ISREG(info.st_mode), f"Expected a regular file: {name}")
        if info.st_nlink > 1:
            key = info.st_dev, info.st_ino
            other = linked.setdefault(key, name)
            require(name == other, f"Replace the hard link between {name} and {other} with separate copies")
        return info

    # A source linked back to its generated file would hide drift.
    check_path(root / DEBUG_SCHEMA)
    for path in (root / TREE / "queries").glob("*.scm"):
        check_path(path)
    expected = generated(root)
    changed = []
    for name, data in expected.items():
        path = root / name
        info = check_path(path)
        if info and path.read_bytes() == data:
            continue
        # Staging trees can share unchanged files with another checkout.
        if sync and info:
            require(info.st_nlink == 1, f"Refusing to write through a hard link: {name}")
        changed.append(name)
    if sync:
        for name in changed:
            path = root / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(expected[name])
    return changed


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="report drift without changing files")
    mode.add_argument("--sync", action="store_true", help="update generated editor files")
    parser.add_argument("--vsix", type=Path, help="also require a matching packaged extension")
    args = parser.parse_args()
    if args.sync and args.vsix:
        parser.error("Use --check --vsix after packaging")
    try:
        changed = drift(ROOT, args.sync)
        for path in changed:
            print(("Updated " if args.sync else "Out of sync: ") + path)
        if changed and not args.sync:
            print("Run python3 -B tools/sync_editors.py --sync", file=sys.stderr)
            return 1
        if args.vsix:
            check_vsix(ROOT, args.vsix)
    except (ValueError, KeyError, OSError, BadZipFile, ET.ParseError, OverflowError) as exc:
        print(f"Editor check failed: {exc}", file=sys.stderr)
        return 1
    print("Editor sources match" + (" and VSIX verified" if args.vsix else ""))
    return 0


if __name__ == "__main__":
    sys.exit(main())
