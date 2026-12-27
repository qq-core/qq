#!/usr/bin/env python3
"""Check the discovery metadata that registries read from a packaged extension."""

import json
from pathlib import PurePosixPath
import struct
import sys
import xml.etree.ElementTree as ET
from zipfile import ZipFile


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
    header = b"\x89PNG\r\n\x1a\n" + struct.pack(">I4sII", 13, b"IHDR", 256, 256)
    if icon not in archive.namelist() or not archive.read(icon).startswith(header):
        problems.append("VSIX lacks a 256 by 256 PNG extension icon")

    contributes = pkg["contributes"]
    languages = {lang["id"]: lang.get("icon") for lang in contributes["languages"]}
    icons = {mode: f"./media/qq-{mode}.svg" for mode in ("light", "dark")}
    for name in ("qq", "qq-py", "qq-js", "qq-go"):
        if languages.get(name) != icons:
            problems.append(f"Missing light or dark icon for {name}")
    themes = {item["id"]: item["path"] for item in contributes.get("iconThemes", [])}
    theme_path = PurePosixPath("extension", themes.get("qq-icons", ""))
    if str(theme_path) not in archive.namelist():
        return problems + ["VSIX lacks the qq file icon theme"]
    theme = json.loads(archive.read(str(theme_path)))
    for mode, icon_path in icons.items():
        expected = PurePosixPath("extension", icon_path)
        if str(expected) not in archive.namelist() or ET.fromstring(archive.read(str(expected))).find("{*}path") is None:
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


def check_listing(archive_path: str) -> list[str]:
    with ZipFile(archive_path) as archive:
        pkg = json.loads(archive.read("extension/package.json"))
        manifest = ET.fromstring(archive.read("extension.vsixmanifest"))
        return check_manifest(archive, pkg, manifest)


if __name__ == "__main__":
    if problems := check_listing(sys.argv[1]):
        raise SystemExit("\n".join(problems))
    print("Verified VSIX engine range, discovery tags, project links, gallery branding and file icons")
