#!/usr/bin/env python3
"""Check the discovery metadata that registries read from a packaged extension."""

import binascii
import json
from pathlib import PurePosixPath
import struct
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile

READING_SUFFIXES = {"qq-py": "py", "qq-js": "ts", "qq-go": "go"}
LANGUAGE_IDS = ("qq", *READING_SUFFIXES)


def language_files(pkg, read_file):
    """Check language contributions and return the files they require."""
    contributions = pkg["contributes"]
    entries = contributions["languages"]
    languages = {item["id"]: item for item in entries}
    if len(entries) != len(LANGUAGE_IDS) or languages.keys() != set(LANGUAGE_IDS):
        raise ValueError("Register qq and its three reading view languages")

    for name, item in languages.items():
        # Exact names take precedence over suffixes and can select the wrong language.
        pattern = [f"qq/**/*.qq.{READING_SUFFIXES[name]}"] if name in READING_SUFFIXES else []
        if (item.get("extensions", []) != ([".qq"] if name == "qq" else [])
                or item.get("filenamePatterns", []) != pattern
                or item.get("filenames", []) != [] or item.get("firstLine", "") != ""):
            raise ValueError(f"Wrong VS Code file types for {name}")

    config = "language-configuration.json"
    if PurePosixPath(languages["qq"].get("configuration", "")) != PurePosixPath(config):
        raise ValueError(f"Register {config} for qq")
    if not read_file(config).strip():
        raise ValueError(f"Empty {config}")

    paths = {config}
    grammars = contributions["grammars"]
    if len(grammars) != len(languages) or {item["language"] for item in grammars} != languages.keys():
        raise ValueError("Register one TextMate grammar per language")
    for item in grammars:
        name = item["language"]
        path, scope = f"syntaxes/{name}.tmLanguage.json", f"source.{name}"
        if PurePosixPath(item["path"]) != PurePosixPath(path):
            raise ValueError(f"Wrong TextMate path for {name}")
        if item["scopeName"] != scope or json.loads(read_file(path))["scopeName"] != scope:
            raise ValueError(f"Wrong TextMate scope for {name}")
        paths.add(path)
    return paths


def check_icons(archive: ZipFile, pkg: dict, manifest: ET.Element) -> list[str]:
    problems = []
    icon = "extension/media/icon.png"
    if pkg.get("icon") != "media/icon.png" or manifest.findtext("./{*}Metadata/{*}Icon") != icon:
        problems.append("Package and VSIX metadata must point to media/icon.png")
    assets = [
        (node.get("Path"), node.get("Addressable"))
        for node in manifest.findall("./{*}Assets/{*}Asset")
        if node.get("Type") == "Microsoft.VisualStudio.Services.Icons.Default"
    ]
    if assets != [(icon, "true")]:
        problems.append("VSIX must advertise the extension icon as its default icon asset")
    if icon not in archive.namelist() or not complete_icon_png(archive.read(icon)):
        problems.append("VSIX lacks a complete 256 by 256 PNG extension icon")

    contributes = pkg["contributes"]
    languages = {lang["id"]: lang.get("icon") for lang in contributes["languages"]}
    icons = {mode: f"./media/qq-{mode}.svg" for mode in ("light", "dark")}
    for name in LANGUAGE_IDS:
        if languages.get(name) != icons:
            problems.append(f"Missing light or dark icon for {name}")
    themes = {item["id"]: item["path"] for item in contributes.get("iconThemes", [])}
    theme_path = PurePosixPath("extension", themes.get("qq-icons", ""))
    if str(theme_path) not in archive.namelist():
        return problems + ["VSIX lacks the qq file icon theme"]
    theme = json.loads(archive.read(str(theme_path)))
    for mode, icon_path in icons.items():
        expected = PurePosixPath("extension", icon_path)
        if str(expected) not in archive.namelist() or not svg_has_path(archive.read(str(expected))):
            problems.append(f"VSIX lacks the {mode} qq mark")
        mappings = theme if mode == "dark" else theme.get("light", {})
        for key, name in (("fileExtensions", "qq"), ("fileNames", "qq.toml")):
            ref = mappings.get(key, {}).get(name)
            path = theme["iconDefinitions"].get(ref, {}).get("iconPath", "")
            if theme_path.parent / path != expected:
                problems.append(f"Incorrect {mode} theme mapping for {name}")
    return problems


def check_manifest(archive: ZipFile, pkg: dict, manifest: ET.Element) -> list[str]:
    problems = check_icons(archive, pkg, manifest)
    try:
        language_files(pkg, lambda path: archive.read("extension/" + path))
    except (KeyError, ValueError) as exc:
        problems.append(str(exc))
    categories = pkg["categories"]
    if manifest.findtext("./{*}Metadata/{*}Categories") != ",".join(categories):
        problems.append("VSIX categories differ from package.json")
    if manifest.findtext("./{*}Metadata/{*}Description") != pkg["description"]:
        problems.append("VSIX description differs from package.json")
    debugger = any(item["type"] == "qq" for item in pkg["contributes"].get("debuggers", []))
    if debugger != ("Debuggers" in categories):
        problems.append("The Debuggers category must match the qq debugger contribution")

    tags = set(manifest.findtext("./{*}Metadata/{*}Tags", "").split(","))
    missing = (set(pkg["keywords"]) | {"__ext_qq"}) - tags
    if missing:
        problems.append(f"VSIX metadata lacks discovery tags {', '.join(sorted(missing))}")

    nodes = manifest.findall("./{*}Metadata/{*}Properties/{*}Property")
    engines = [node.get("Value") for node in nodes if node.get("Id") == "Microsoft.VisualStudio.Code.Engine"]
    if engines != [pkg["engines"]["vscode"]]:
        problems.append("VSIX must declare the VS Code engine range from package.json exactly once")

    properties = {node.get("Id"): node.get("Value") for node in nodes}
    for label, expected in (("Learn", pkg["homepage"]), ("Support", pkg["bugs"]["url"])):
        if properties.get(f"Microsoft.VisualStudio.Services.Links.{label}") != expected:
            problems.append(f"VSIX metadata lacks the {label} link to {expected}")
    for field, expected in (("color", "#153d37"), ("theme", "dark")):
        value = properties.get(f"Microsoft.VisualStudio.Services.Branding.{field.title()}")
        if pkg.get("galleryBanner", {}).get(field) != expected or value != expected:
            problems.append(f"Incorrect gallery banner {field}")

    if "extension/test_package_vsix.py" in archive.namelist():
        problems.append("VSIX includes the archive regression test")
    return problems


def complete_icon_png(data: bytes) -> bool:
    header = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 256, 256)
    if not data.startswith(header):
        return False
    offset = 8
    has_data = False
    while offset + 12 <= len(data):
        size, kind = struct.unpack_from(">I4s", data, offset)
        end = offset + 8 + size
        if end + 4 > len(data) or binascii.crc32(data[offset + 4:end]) != struct.unpack_from(">I", data, end)[0]:
            return False
        if kind == b"IEND":
            return size == 0 and has_data
        has_data |= kind == b"IDAT" and size > 0
        offset = end + 4
    return False


def svg_has_path(data: bytes) -> bool:
    svg = ET.fromstring(data)
    ns = "{http://www.w3.org/2000/svg}"
    return svg.tag == ns + "svg" and any(path.get("d", "").strip() for path in svg.iter(ns + "path"))


def check_listing(archive_path: str) -> list[str]:
    with ZipFile(archive_path) as archive:
        pkg = json.loads(archive.read("extension/package.json"))
        manifest = ET.fromstring(archive.read("extension.vsixmanifest"))
        return check_manifest(archive, pkg, manifest)


if __name__ == "__main__":
    if problems := check_listing(sys.argv[1]):
        raise SystemExit("\n".join(problems))
    print("Verified VSIX language registration, engine range, discovery tags, project links, branding and file icons")
