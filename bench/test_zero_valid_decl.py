"""Check type annotation syntax, signature round trips and package trust."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from test_mod_cache_check import Trial, change, require, require_running_image
from test_pkg_unsafe_policy import Project, ROOT


ANNOTATED = """@zero_valid
struct Point: x,y uint
@zero_valid
packed struct Word: tag byte, value uint
@zero_valid
struct Wrapper<T>: item T
@non_exhaustive
@zero_valid
enum Maybe<T>: empty item(value T)
@zero_valid @non_exhaustive enum Ready: no yes
struct Plain: n uint
"""


def run(tool, root, config, *args, code=0):
    result = subprocess.run([tool, *args], cwd=root, env=config, text=True,
                            capture_output=True, timeout=30)
    require(result.returncode == code and not result.stderr, (tool, args, result))
    return result.stdout


def signatures(root, qq, qqc):
    root.mkdir()
    config = {"HOME": str(root), "TMPDIR": str(root), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    (root / "example.qq").write_text(ANNOTATED)
    (root / "bad.qq").write_text("@zero_valid\nmain() uint: 0\n")
    (root / "opaque.qq").write_text("@zero_valid extern struct Foreign\n")
    (root / "duplicate.qq").write_text("@zero_valid\n@zero_valid\nstruct Point: x uint\n")
    (root / "formatted.qq").write_text(run(qq, root, config, "fmt", "example.qq"))
    expected = {"Point", "Word", "Wrapper", "Maybe", "Ready", "Plain"}
    for tool in (qq, qqc):
        for arg in ("example.qq", "formatted.qq"):
            data = json.loads(run(tool, root, config, "sigs", "--no-deps", "--json", arg))
            module, = data["modules"]
            types = {item["name"]: item for kind in ("structs", "enums") for item in module[kind]}
            require(set(types) == expected, types)
            for name in expected - {"Plain"}:
                require(types[name].get("zero_valid") is True, types[name])
            require("zero_valid" not in types["Plain"], types["Plain"])
            for name in ("Maybe", "Ready"):
                require(types[name].get("non_exhaustive") is True, types[name])
            require(types["Word"].get("packed") is True, types["Word"])
            for name in ("Wrapper", "Maybe"):
                require(types[name].get("type_params") == ["T"], types[name])
        text = run(tool, root, config, "sigs", "--no-deps", "example.qq")
        require(text.count("@zero_valid ") == len(expected) - 1 and text.count("@non_exhaustive ") == 2, text)
        for case, line, message in (("bad", 1, "requires a record or enum declaration"),
                                    ("opaque", 1, "requires a record or enum declaration"),
                                    ("duplicate", 2, "duplicate '@zero_valid' attribute")):
            value = run(tool, root, config, "check", "--json", f"{case}.qq", code=1)
            errors = json.loads(value)["errors"]
            require(len(errors) == 1 and errors[0]["code"] == "E012" and errors[0]["line"] == line,
                    (tool, case, errors))
            require(message in errors[0]["msg"], (tool, case, errors))


def package_trust(root, qq, qqc, placement):
    p = Project(root, qq, qqc)
    declaration = "@non_exhaustive\n@zero_valid\nenum _Private<T>: empty item(value T)\n"
    source = "value() uint: 7\n"
    if placement == "entry":
        p.package("marker", declaration + source)
        path, symbol = "src/lib.qq", "marker._Private"
    elif placement == "imported":
        pkg = p.package("marker", "import detail\nvalue() uint: detail.inner()\n")
        path, symbol = "src/detail.qq", "detail._Private"
        (pkg / path).write_text(declaration + "inner() uint: 7\n")
    else:
        pkg = p.package("marker", source)
        path, symbol = "src/unused.qq", ""
        (pkg / path).write_text(declaration)
    (p.src / "main.qq").write_text("import marker\nmain() uint: marker.value()\n")
    manifest = 'name="client"\n[deps]\nmarker="1.0.0"\n[allow-unsafe]\n'
    p.doc.write_text(manifest + 'marker=["trust"]\n')
    p.run("sync", "--allow-effects=pure", fail=("effect_denied:trust",))
    p.run("sync", "--allow-effects=trust")
    p.both()

    p.doc.write_text(manifest + 'marker=["mem"]\n')
    before = p.snapshot()
    denial = ("unsafe_policy", "marker", "trust", "_Private", "[allow-unsafe]")
    p.run("sync", "--locked", fail=denial)
    for tool in (qq, qqc):
        err = p.run("check", tool=tool, fail=denial)["errors"][0]
        if placement == "unloaded":
            require("unused.qq:2" in err["msg"], (tool, err))
        else:
            require((err["line"], err["col"]) == (2, 1), (tool, err))
    p.unchanged(before)

    if placement == "unloaded":
        # The package scanner covers every file. The audit lists only loaded modules.
        require(p.run("pkg-audit") == [], path)
    else:
        expected = [{"package": "marker", "capability": "trust", "required_by": [
            {"function": symbol, "file": path, "line": 2},
        ]}]
        audited = p.run("pkg-audit")
        require(audited == expected, (audited, expected))
        report = run(qq, p.app, p.config, "pkg-audit")
        require("marker trust (missing grant)\n" in report, report)


def mounted_trust(root, qq, qqc):
    p = Project(root, qq, qqc)
    outer = p.base / "outer"
    inner = outer / "inner"
    inner.mkdir(parents=True)
    for package in (outer, inner):
        (package / "qq.toml").write_text(f'name="{package.name}"\nversion="1.0.0"\n')
        (package / "lib.qq").write_text("value() uint: 3\n")
    (inner / "helper.qq").write_text("@zero_valid\nstruct _Private: n uint\nvalue() uint: 7\n")
    (p.src / "main.qq").write_text("import outer/inner/helper as a\nimport inner/helper as b\nmain() uint: a.value()+b.value()\n")
    manifest = ('name="client"\n[deps]\nouter={path="../outer"}\ninner={path="../outer/inner"}\n'
                '[allow-unsafe]\n')
    p.doc.write_text(manifest + 'inner=["trust"]\nouter=["trust"]\n')
    p.run("sync", "--allow-effects=pure", fail=("effect_denied:trust",))
    p.run("sync", "--allow-effects=trust")
    p.both()
    expected = [
        {"package": name, "capability": "trust", "required_by": [
            {"function": "helper._Private", "file": path, "line": 1},
        ]}
        for name, path in (("inner", "helper.qq"), ("outer", "inner/helper.qq"))
    ]
    for granted, denied in (("inner", "outer"), ("outer", "inner")):
        p.doc.write_text(manifest + f'{granted}=["trust"]\n')
        before = p.snapshot()
        for tool in (qq, qqc):
            checked = p.run("check", tool=tool, fail=("[allow-unsafe]",))
            error, = checked["errors"]
            prefix = f"unsafe_policy: dependency '{denied}' uses disallowed capability 'trust' in '"
            require(error["msg"].startswith(prefix) and "_Private'" in error["msg"], (tool, error))
        actual = p.run("pkg-audit")
        require(actual == expected, (actual, expected))
        report = run(qq, p.app, p.config, "pkg-audit")
        headings = [line for line in report.splitlines() if not line.startswith("  ")]
        desired = [f"{name} trust ({'granted' if name == granted else 'missing grant'})"
                   for name in ("inner", "outer")]
        require(headings == desired, report)
        p.unchanged(before)


def cached_declaration(root, qq):
    root.mkdir()
    trial = Trial(root, qq)
    struct = "struct Point: x uint\n"
    body = "value() uint: 19\n"
    change(trial.core, struct + body)
    pristine = trial.compare()
    graph, = trial.records("graph")
    plain = graph.read_bytes()

    change(trial.core, "@zero_valid " + struct + body)
    require(trial.compare() == pristine, "the annotation changed ordinary check output")
    annotated = graph.read_bytes()
    require(annotated != plain, "adding the annotation did not refresh the checked declarations")

    change(trial.core, struct + body)
    # Revisit the declaration graph even though the plain source has been checked before.
    for marker in trial.records("ok"):
        marker.unlink()
    require(trial.compare() == pristine, "removing the annotation changed ordinary check output")
    require(graph.read_bytes() != annotated, "removing the annotation did not refresh the checked declarations")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    args = parser.parse_args()
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-zero-valid-") as scratch:
        root = Path(scratch).resolve()
        signatures(root / "syntax", qq, qqc)
        if require_running_image():
            cached_declaration(root / "cache", qq)
        mounted_trust(root / "mounts", qq, qqc)
        for placement in ("entry", "imported", "unloaded"):
            package_trust(root / placement, qq, qqc, placement)
    print("Zero-valid declarations and package trust agree")


if __name__ == "__main__":
    main()
