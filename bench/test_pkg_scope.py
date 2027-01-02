#!/usr/bin/env python3
"""Compare package visibility in both compilers, including peers and lock-only snapshots."""
import argparse
import json
import os
import subprocess
import tempfile
from pathlib import Path

from pkg_mvs_fixture import Project, V, manifest, package
from pkg_vendor_cases import command
from pkg_workspace_cases import expect as equal, no_locks, output, require_cases
from test_pkg_vendor import execute
from test_invocation_errors import usage_error

ROOT = Path(__file__).resolve().parents[1]


def live_registry(p):
    # A live parent can stop declaring a registry route even when every snapshot still exists.
    package(p.registry, "relay", common=V)
    package(p.registry, "fallback", common=V)
    p.select("ws/app")
    ws = p.app.parent
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    p.lock = ws / "qq.lock"
    bridge = 'bridge = { path = "../bridge" }\n'
    live = manifest("bridge", V, {"relay": "^1.0.0"})
    live += 'leaf = { path = "../real/leaf" }\n'
    for name, text in (("real/leaf", manifest("leaf", V, {})), ("bridge", live),
                       ("driver", manifest("driver", V, {}, "[deps]\n" + bridge)),
                       ("backup", manifest("backup", V, {"common": V}))):
        path = ws / name
        path.mkdir(parents=True)
        (path / "qq.toml").write_text(text)
        (path / "lib.qq").write_text("value() int: 1\n")
    direct = p.doc.read_text() + '[deps]\ndriver = { path = "../driver" }\n'
    backup = 'backup = { path = "../backup" }\n'
    fallback = f'fallback = "{V}"\n'
    p.doc.write_text(direct + backup + fallback)
    p.sync(driver=V, bridge=V, leaf=V, relay=V, common=V, backup=V, fallback=V)
    p.cmd("vendor")
    p.registry.rename(p.base / "offline-registry")
    p.cache.rename(p.base / "offline-cache")

    def imports(*names, hidden=""):
        source = "".join(f"import {name}\n" for name in names)
        body = " + ".join(f"{name}.value()" for name in names)
        (p.app / "src/main.qq").write_text(f"{source}main() int: {body}\n")
        before = p.snapshot()
        for tool in p.qq, p.qqc:
            row = p.query("check", tool=tool, ok=not hidden)
            if hidden and (row["errors"][0]["code"] != "E108" or hidden not in row["errors"][0]["msg"]):
                raise AssertionError((names, hidden, row))
        if p.snapshot() != before or p.cache.exists():
            raise AssertionError("import changed the offline project")

    local = ws / "bridge/qq.toml"
    p.doc.write_text(direct)
    imports("common", "relay")
    for changed in live.replace("[deps]", "[dev-deps]"), live.replace("^1.0.0", ">=1.5.0 <2.0.0"):
        local.write_text(changed)
        imports("common", hidden="common")
        imports("relay", hidden="relay")
    for alternate in backup, fallback:
        p.doc.write_text(direct + alternate)
        imports("common")
        imports("common", "relay", hidden="relay")
    # A local module must still resolve after its registry namesake goes out of scope.
    module = p.app / "src/relay.qq"
    module.write_text("local_only() int: 1\n")
    for first, second in ("relay", "common"), ("common", "relay"):
        source = f"import {first}\nimport {second}\nmain() int: relay.local_only() + common.value()\n"
        (p.app / "src/main.qq").write_text(source)
        p.check()
    module.unlink()

    # A missing driver can also supply a recorded path past the stale live bridge.
    p.doc.write_text(direct + bridge)
    (ws / "driver").rename(p.base / "offline-driver")
    imports("common", "relay")
    (p.base / "offline-driver").rename(ws / "driver")
    p.doc.write_text(direct)
    if os.name != "nt":
        leaf, away = ws / "real/leaf", p.base / "offline-leaf"
        (ws / "alias").symlink_to(leaf.parent, target_is_directory=True)
        leaf.rename(away)
        local.write_text(live.replace("../real/leaf", "../alias/leaf"))
        imports("common", "bridge")
        local.write_text(live)
        leaf.symlink_to(away, target_is_directory=True)
        imports("common", hidden="common")
        (p.app / "src/main.qq").write_text("import bridge\nmain() int: bridge.value()\n")
        p.check(fail="drift:leaf")
    (ws / "bridge").rename(p.base / "offline-bridge")
    imports("common", "relay")


def vendored_path_alias(p):
    if os.name == "nt":
        return
    p.select("ws/app", bridge=V)
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    bridge, leaf = ws / "bridge", ws / "bridge/leaf"
    leaf.mkdir(parents=True)
    alias = ws / "alias"
    alias.symlink_to(bridge, target_is_directory=True)
    workspace = ws / "qq.toml"
    workspace.write_text('[workspace]\nmembers = ["app", "bridge", "bridge/leaf"]\n')
    bare = p.doc.read_text().split("[deps]\n", 1)[0]
    p.doc.write_text(bare + '[deps]\nbridge = { path = "../bridge" }\n')
    (bridge / "qq.toml").write_text(manifest("bridge", V, {}, '[deps]\nleaf = { path = "../alias/leaf" }\n'))
    (bridge / "lib.qq").write_text("import leaf\nvalue() int: leaf.value()\n")
    (leaf / "qq.toml").write_text(manifest("leaf", V, {}))
    (leaf / "lib.qq").write_text("value() int: 7\n")

    p.sync(bridge=V, leaf=V)
    equal(command(p, "vendor", cwd=ws), {"ok": True, "n": 2})
    p.cache.rename(p.base / "previous-cache")
    p.doc.write_text(bare)
    before = p.snapshot()
    (leaf / "lib.qq").write_text("value() int: 9\n")
    execute(p, cold=True)

    workspace.write_text('[workspace]\nmembers = ["app", "bridge"]\n')
    offline = leaf.rename(p.base / "offline-leaf")
    execute(p, cold=True)
    offline.rename(leaf)

    replacement = ws / "replacement/leaf"
    replacement.mkdir(parents=True)
    (replacement / "qq.toml").write_text(manifest("leaf", V, {}))
    (replacement / "lib.qq").write_text("value() int: 11\n")
    alias.unlink()
    alias.symlink_to(replacement.parent, target_is_directory=True)
    p.check(fail="drift:leaf")
    if p.snapshot() != before or p.cache.exists():
        raise AssertionError("offline alias changed the manifest, lock or cache")


def check(qq: Path, qqc: Path, root: Path):
    config = dict(os.environ, QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                  QQ_CACHE_DIR=str(root / "checks"), QQ_STD=str(ROOT / "std"))
    failures = []

    def run(tool, cwd, *args):
        return subprocess.run([tool, *args], cwd=cwd, env=config, capture_output=True, text=True, timeout=30)

    def report(cwd, *args, error=None):
        code = int(error is not None)
        row = json.loads(output(qq, cwd, config, *args, "--json", code=code))
        if error is not None:
            equal(row, {"ok": False, "err": error})
        elif row.get("ok") is not True:
            raise AssertionError((cwd, args, row))
        return row

    def reject(tool, cwd, *args, reason="", code=1):
        result = run(tool, cwd, *args)
        message = usage_error(result) if "--json" in args else result.stderr
        if result.returncode != code or not message or reason not in message:
            raise AssertionError((code, reason, result))

    def manifest(path, regular=(), dev=()):
        (path / "src").mkdir(parents=True, exist_ok=True)
        text = f'name = "{path.name}"\nversion = "1.0.0"\n'
        for section, names in (("deps", regular), ("dev-deps", dev)):
            if names:
                text += f'[{section}]\n'
                for name in names:
                    rel = Path(os.path.relpath(root / name, path)).as_posix()
                    text += f'{name} = {{ path = "{rel}" }}\n'
        (path / "qq.toml").write_text(text)

    def expect(case, path, name, value=None, *, test=False):
        # Exercise both peer lookup and explicit imports with either entry selection.
        mismatches = []
        command = "test" if test else "run"
        entries = [("src/main.qq",)] if test else [(), ("src/main.qq",)]
        body = f"main() int: {name}.value()\n"
        if test:
            condition = ">0" if value is None else f"=={value}"
            body = f'test "active package": assert({name}.value(){condition})\n'
        for prefix in ("", f"import {name}\n"):
            (path / "src/main.qq").write_text(prefix + body)
            for tool in (qq, qqc):
                for files in entries:
                    if test and value is not None:
                        result = run(tool, path, command, "--json", "-t", "interp", *files)
                        require_cases(result, files, "active package")
                        continue
                    p = run(tool, path, command, "-t", "interp", *files)
                    output = p.stdout + p.stderr
                    if value is None:
                        ok = p.returncode == 1 and "E108" in output and name in output
                    else:
                        ok = p.returncode == value
                    if not ok:
                        mode = "import" if prefix else "peer"
                        entry = "file" if files else "default"
                        mismatches.append(f"{tool.name}/{mode}/{entry}={p.returncode}")
        if mismatches:
            failures.append(f"{case} {name} expected {value or 'E108'} | " + ", ".join(mismatches))

    plain, ws = root / "plain", root / "workspace"
    app, other = ws / "app", ws / "other"
    fixture, helper = root / "fixture", root / "helper"
    manifest(helper)
    manifest(fixture, regular=["helper"])
    (fixture / "src/lib.qq").write_text("import helper\nvalue() int: helper.value()\n")
    leaf = helper / "src/lib.qq"
    leaf.write_text("value() int: 7\n")
    manifest(plain, dev=["fixture"])
    manifest(app)
    manifest(other, dev=["fixture"])
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "other"]\n')
    for project in (plain, ws):
        equal(report(project, "sync")["n"], 2)
    leaf.write_text("value() int: 9\n")

    for name in ("fixture", "helper"):
        expect("own dev", plain, name)
        expect("own test", plain, name, 9, test=True)
        expect("sibling dev", app, name)
        expect("sibling test", app, name, test=True)
    expect("member test", other, "fixture", 9, test=True)
    local = app / "src/fixture.qq"
    local.write_text("value() int: 11\n")
    expect("local fallback", app, "fixture", 11)
    local.unlink()

    # An active route wins even if a sibling or a dev edge reaches the same pin.
    manifest(other, regular=["fixture"])
    expect("sibling regular", app, "helper")
    manifest(app, regular=["fixture"], dev=["fixture", "helper"])
    expect("shared root", app, "fixture", 9)
    expect("shared child", app, "helper", 9)

    manifest(other)
    manifest(app, regular=["fixture"], dev=["helper"])
    expect("regular parent of dev-only name", app, "helper", 9)

    # An incomplete sibling edit cannot affect an active route. Classifying
    # a lock-only snapshot still requires every sibling declaration.
    for delimiter in ("", '"' * 3, "'" * 3):
        prefix = f"description={delimiter}\n[workspace]\n{delimiter}\n" if delimiter else ""
        (other / "qq.toml").write_text(prefix + 'name="other"\n[deps]\nworkspace="1.0.0"\nfixture = "\n')
        expect("active child during a sibling edit", app, "helper", 9)
    manifest(app, dev=["fixture"])
    local.write_text("value() int: 11\n")
    expect("local shadows an inactive dev pin during a sibling edit", app, "fixture", 11)
    local.unlink()
    expect("own test during a sibling edit", app, "fixture", 9, test=True)
    manifest(app)
    (app / "src/main.qq").write_text("import helper\nmain() int: helper.value()\n")
    for tool in qq, qqc:
        reject(tool, app, "run", "-t", "interp")
    p = run(qq, ws, "sync", "--locked")
    if p.returncode != 1:
        raise AssertionError(p)

    # The workspace root determines membership, so its metadata is mandatory.
    manifest(other)
    manifest(app, regular=["fixture"])
    root_doc = ws / "qq.toml"
    clean = root_doc.read_text()
    root_doc.write_text(clean + "[deps]\ntypo = 123\n")
    for tool in qq, qqc:
        reject(tool, app, "run", "-t", "interp", reason="bad_workspace_manifest")
    root_doc.write_text(clean)

    outer = root / "overlap"
    normal, nested = outer / "normal", outer / "nested"
    inner = nested / "inner"
    for project in normal, nested, inner:
        manifest(project, dev=["fixture"] if project == nested else ())
        (project / "src/main.qq").write_text('main() int: 0\ntest "member": assert(true)\n')
    with (nested / "qq.toml").open("a") as file:
        file.write('[workspace]\nmembers = ["inner"]\n')
    outer_doc = outer / "qq.toml"
    outer_doc.write_text('[workspace]\nmembers = ["normal"]\n')
    for project in outer, nested:
        report(project, "sync")
    equal(report(nested, "why", "fixture")["path"], ["fixture"])
    no_locks(outer)
    for member in "nested", "nested/inner":
        outer_doc.write_text(f'[workspace]\nmembers = ["normal", "{member}"]\n')
        reason = f"workspace_nested_member:{member}"
        for args in (("sync",), ("why", "fixture")):
            report(outer, *args, error=reason)
        reject(qq, outer, "test", "--workspace", "-t", "interp", "--json", code=2, reason=reason)
        for tool in qq, qqc:
            reject(tool, normal, "run", "-t", "interp", reason=reason)
        no_locks(outer)

    deep_root = root / "deep"
    relative = "/".join(["d"] * 64)
    deep = deep_root / relative
    deep_fixture = deep.with_name("fixture")
    manifest(deep_fixture)
    manifest(deep)
    (deep / "qq.toml").write_text('[deps]\nfixture = { path = "../fixture" }\n')
    (deep / "src/main.qq").write_text(
        'import fixture\nmain() int: fixture.value()\ntest "deep member": assert(fixture.value() == 7)\n'
    )
    (deep_fixture / "src/lib.qq").write_text("value() int: 7\n")
    (deep_root / "qq.toml").write_text(f'[workspace]\nmembers = ["{relative}"]\n')
    equal(report(deep_root, "sync")["n"], 1)
    caller = deep / "src"
    marker = caller / "qq.toml"
    marker.touch()
    lock_bytes = (deep_root / "qq.lock").read_bytes()
    for args in (("sync", "--locked"), ("vendor",)):
        equal(report(caller, *args)["n"], 1)
    equal(report(caller, "why", "fixture")["path"], ["fixture"])
    for tool in qq, qqc:
        output(tool, deep, config, "run", "-t", "interp", code=7)
    p = run(qq, caller, "test", "--workspace", "-t", "interp", "--json")
    require_cases(p, [caller / "main.qq"], "deep member")
    marker.write_text('name = "unlisted"\n')
    report(caller, "vendor", error="workspace_package_missing")
    reject(qq, caller, "test", "--workspace", "-t", "interp", "--json", code=2, reason="workspace_package_missing")
    equal((deep_root / "qq.lock").read_bytes(), lock_bytes)
    no_locks(deep)

    # Removing the final declaration leaves the verified snapshot available offline.
    for path in (plain, app, other):
        manifest(path)
    for path in (fixture, helper):
        path.rename(root / f"{path.name}-offline")
    for path in (plain, app):
        expect("orphan", path, "fixture", 7)
    # A bridge can still use its locked dependency after the app stops declaring the bridge.
    # The bridge loading the module cannot make the app's dev dependency visible in production.
    client, bridge, leaf = (root / name for name in ("scope_client", "scope_bridge", "scope_leaf"))
    manifest(leaf)
    manifest(bridge, regular=["scope_leaf"])
    manifest(client, regular=["scope_bridge"], dev=["scope_leaf"])
    (leaf / "src/lib.qq").write_text("value() int: 23\n")
    (bridge / "src/lib.qq").write_text(
        'import scope_leaf as leaf\nimport "./offset" as adjustment\nimport "./worker"\n'
        "value() int: leaf.value() + scope_leaf.value() + adjustment.value() + worker.value()\n"
    )
    (bridge / "src/offset.qq").write_text("value() int: 2\n")
    (bridge / "src/worker.qq").write_text("value() int: offset.value()\n")
    for cmd in ("sync", "vendor"):
        equal(report(client, cmd)["n"], 2)
    manifest(client, dev=["scope_leaf"])
    source = client / "src/main.qq"
    source.write_text("import scope_bridge as b\nmain() int: b.value() + scope_bridge.value()\n")
    for tool in qq, qqc:
        output(tool, client, config, "run", "-t", "interp", code=100)
    for prefix, name in (("", "scope_leaf"), ("import scope_leaf as leaf\n", "leaf")):
        source.write_text(f"import scope_bridge\n{prefix}main() int: scope_bridge.value() + {name}.value()\n")
        for tool in qq, qqc:
            p = run(tool, client, "run", "-t", "interp")
            if p.returncode != 1 or "E108" not in p.stderr or name not in p.stderr:
                failures.append(f"{tool.name} {name} expected E108, got {p.returncode}: {p.stderr}")
    (client / "src/scope_leaf.qq").write_text("value() int: 9\n")
    # Read a local peer after the bridge has already reserved the package's name.
    (client / "src/extra.qq").write_text("value() int: scope_leaf.value()\n")
    (client / "src/later.qq").write_text("value() int: extra.value()\n")
    for imports, member in (
        ("import scope_bridge\nimport later\n", "later"),
        ('import "./scope_leaf" as early\nimport scope_bridge\n', "early"),
    ):
        source.write_text(f"{imports}main() int: scope_bridge.value() + {member}.value()\n")
        for tool in qq, qqc:
            p = run(tool, client, "run", "-t", "interp")
            if p.returncode != 59 or p.stderr:
                failures.append(f"{tool.name} local peer via {member} expected 59, got {p.returncode}: {p.stderr}")
    if os.name != "nt":
        # The editor harness uses POSIX pipe readiness.
        from lsp_harness import Client, stdio_process

        (client / "src/scope_leaf.qq").unlink()
        late = client / "src/late.qq"
        late.write_text('import "./unreadable"\nvalue() int: 5\n')
        (client / "src/unreadable.qq").write_bytes(b"\xff")
        body = "main() int: late.value() + scope_leaf.value()"
        source.write_text(f"import scope_bridge\nimport late\n{body}\n")
        # The leaf loads before the unrelated invalid source stops the editor check.
        with stdio_process([qq, "lsp"], cwd=client, env=config) as proc:
            editor = Client(proc)
            editor.call("initialize", {})
            editor.send("initialized", {})
            uri = source.as_uri()
            diags = editor.edit("Open", source.read_text(), 1, uri)
            if not any(d["code"] == "E001" and "invalid UTF-8" in d["message"] for d in diags):
                raise AssertionError(diags)
            local_hit = editor.definition(2, body.index("value"), uri)
            hidden_hit = editor.definition(2, body.rindex("value"), uri)
            if not local_hit or local_hit["uri"] != late.as_uri() or hidden_hit is not None:
                raise AssertionError((local_hit, hidden_hit))
            editor.call("shutdown", None)
            editor.send("exit", None)

    scope = root / "origin-workspace"
    scope_app = scope / "app"
    checkout = root / "checkout"
    driver, backup, replacement = checkout / "driver", root / "backup", root / "replacement"
    manifest(scope_app)
    clean = (scope_app / "qq.toml").read_text()
    (scope / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    for path in (driver, backup, replacement):
        manifest(path)
        (path / "src/lib.qq").write_text("value() int: 1\n")
        if path != replacement:
            with (path / "qq.toml").open("a") as doc:
                doc.write('[deps]\nleaf = "1.0.0"\n')
    if os.name != "nt":
        (root / "alias").symlink_to(checkout, target_is_directory=True)
    original = "../../checkout/driver" if os.name == "nt" else "../../alias/driver"
    changed = "../../replacement"

    def declare_driver(path, alternate=False, dev=None):
        text = clean + f'[deps]\ndriver = {{ path = "{path}" }}\n'
        if alternate:
            text += 'backup = { path = "../../backup" }\n'
        if dev is not None:
            text += f'[dev-deps]\ndriver = {{ path = "{dev}" }}\n'
        (scope_app / "qq.toml").write_text(text)

    registry, cache = root / "origin-registry", root / "origin-cache"
    (registry / "index").mkdir(parents=True)
    package(registry, "leaf")
    (registry / "pkgs/leaf-1.0.0/lib.qq").write_text("value() int: 37\n")
    config.update(QQ_CACHE=str(cache), QQ_REGISTRY=registry.as_uri())
    declare_driver(original, alternate=True)
    for cmd in ("sync", "vendor"):
        equal(report(scope, cmd)["n"], 3)
    pin_bytes = (scope / "qq.lock").read_bytes()
    registry.rename(root / "registry-offline")
    cache.rename(root / "cache-offline")

    declare_driver(original)
    expect("current local route", scope_app, "leaf", 37)
    if os.name != "nt":
        side = root / "elsewhere"
        (side / "inner").mkdir(parents=True)
        (side / "checkout").mkdir()
        (root / "side").symlink_to(side / "inner", target_is_directory=True)
        link = side / "checkout/driver"
        link.symlink_to(replacement, target_is_directory=True)
        declare_driver("../../side/../checkout/driver")
        expect("symlink resolves to another checkout", scope_app, "leaf")
        link.unlink()
        expect("missing checkout under another parent", scope_app, "leaf")
        declare_driver(original)
    driver.rename(root / "driver-offline")
    expect("unchanged offline local route", scope_app, "leaf", 37)
    declare_driver("../.././checkout/driver")
    expect("equivalent offline local route", scope_app, "leaf", 37)
    declare_driver(original, dev=changed)
    expect("dev edit leaves production route active", scope_app, "leaf", 37)
    expect("stale dev root blocks the test route", scope_app, "leaf", test=True)

    declare_driver(changed)
    report(scope_app, "sync", "--locked", error="drift:driver")
    expect("stale local route", scope_app, "leaf")
    declare_driver(changed, alternate=True)
    expect("alternate current local route", scope_app, "leaf", 37)
    equal((scope / "qq.lock").read_bytes(), pin_bytes)
    no_locks(scope_app)
    if cache.exists():
        raise AssertionError(("offline route recreated the cache", cache))
    if failures:
        raise AssertionError("\n" + "\n".join(failures))
    vendored_path_alias(Project(root / "vendor-alias", qq, qqc))
    live_registry(Project(root / "live-registry", qq, qqc))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-scope-") as tmp:
        check(args.qq.resolve(), args.qqc.resolve(), Path(tmp).resolve())
    print("PASS production and test dependency scope on both compilers")
