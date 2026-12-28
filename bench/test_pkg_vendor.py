#!/usr/bin/env python3
"""Check member-specific dependency chains and replay vendored locks in both compilers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from pkg_why_live_fixture import check_live_routes, check_offline_path_alias
from seed_fixture import seed_copy
from test_pkg_mvs import ROOT, V, Project, manifest, package, run


def config(p, cold):
    if not cold:
        return p.config
    # Each command starts independently, even if another one populated a cache.
    base = Path(tempfile.mkdtemp(dir=p.base))
    return dict(p.config, QQ_CACHE=str(base / "cache"), QQ_CACHE_DIR=str(base / "checks"))


def command(p, *args, cwd=None, cold=False, fail="", tool=None):
    before = p.snapshot()
    result = run(tool or p.qq, args, cwd or p.app, config(p, cold))
    if result.returncode != int(bool(fail)) or result.stderr:
        raise AssertionError(result)
    row = json.loads(result.stdout)
    if row["ok"] != (not fail) or (fail and row["err"] != fail):
        raise AssertionError((args, fail, row))
    if before != p.snapshot():
        raise AssertionError((args, "rewrote manifest or lock"))
    return row


def workspace(p):
    package(p.registry, "mid", common=V)
    package(p.registry, "sibling")
    pkgs = p.registry / "pkgs"
    (pkgs / f"mid-{V}/lib.qq").write_text("import common\nvalue() int: common.value()\n")
    (pkgs / f"common-{V}/lib.qq").write_text("value() int: 7\n")
    p.select("ws/app", mid=V)
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "other"]\n')
    (ws / "other").mkdir()
    (ws / "other/qq.toml").write_text(
        f'name = "other"\n[dev-deps]\ncommon = "{V}"\nsibling = "{V}"\n')
    return ws


def why(p):
    ws = workspace(p)
    # Checkouts can disappear after sync. Explanations use only declarations and pins.
    p.doc.write_text(p.doc.read_text().replace(f'"{V}"', f'{{ path = "../../registry/pkgs/mid-{V}" }}'))
    p.sync(mid=V, common=V, sibling=V)
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    expected = {"ok": True, "path": ["mid", "common"]}
    assert command(p, "why", "common", cwd=p.app / "src") == expected
    assert command(p, "why", "common", cwd=ws) == {"ok": True, "path": ["common"]}
    assert command(p, "why", "sibling", cwd=ws / "other") == {"ok": True, "path": ["sibling"]}
    command(p, "why", "sibling", fail="unreachable:sibling")
    command(p, "why", "absent", fail="not_found:absent")
    (ws / "other/qq.toml").write_text('name = "other"\n[dev-deps]\ngone = { path = "../gone" }\n')
    assert command(p, "why", "common") == expected
    result = subprocess.run([p.qq, "why", "common"], cwd=p.app, env=p.config,
                            capture_output=True, text=True, timeout=30)
    assert result.returncode == 0 and result.stdout == "mid -> common\n" and not result.stderr, result


def why_unlocked_target(p):
    ws = workspace(p)
    member = ws / "other"
    forward = seed_copy(p.base / "forward", p.qqc, forward_to=p.qq)
    tools = p.qq, forward
    for tool in tools:
        command(p, "why", "mid", cwd=ws, fail="missing_lock", tool=tool)
    p.sync(mid=V, common=V, sibling=V)
    local = p.base / "local"
    local.mkdir()
    (local / "qq.toml").write_text(manifest("local", V, {}))
    (local / "lib.qq").write_text("value() int: 1\n")
    package(p.registry, "extra_dev")
    with (member / "qq.toml").open("a") as doc:
        doc.write(f'extra_dev = "{V}"\n[deps]\nlocal = {{ path = "../../local" }}\n')
    offline_registry = p.registry.rename(p.base / "offline")
    offline_cache = p.cache.rename(p.base / "previous")
    offline_local = local.rename(p.base / "offline-local")
    for tool in tools:
        for name in "local", "extra_dev":
            command(p, "why", name, cwd=ws, fail=f"not_locked:{name}", tool=tool)
            command(p, "why", name, cwd=member, fail=f"not_locked:{name}", tool=tool)
            command(p, "why", name, fail=f"not_found:{name}", tool=tool)
        command(p, "why", "absent", cwd=ws, fail="not_found:absent", tool=tool)
        assert command(p, "why", "common", cwd=ws, tool=tool)["path"] == ["common"]
    offline_registry.rename(p.registry)
    offline_cache.rename(p.cache)
    offline_local.rename(local)
    p.sync(mid=V, common=V, sibling=V, local=V, extra_dev=V)
    for tool in tools:
        assert command(p, "why", "local", cwd=ws, tool=tool)["path"] == ["local"]
        assert command(p, "why", "extra_dev", cwd=member, tool=tool)["path"] == ["extra_dev"]


def why_transitive_unlocked_target(p):
    p.select("ws/app", common=V)
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "tools"]\n')
    member = ws / "tools"
    member.mkdir()
    member_doc = member / "qq.toml"
    declaration = 'name = "tools"\n[dev-deps]\nbridge = { path = "../../bridge" }\n'
    member_doc.write_text(declaration)
    bridge, leaf = p.base / "bridge", p.base / "leaf"
    for checkout in bridge, leaf:
        checkout.mkdir()
        (checkout / "lib.qq").write_text("value() int: 1\n")
    (bridge / "qq.toml").write_text(manifest("bridge", V, {}) + '[deps]\nlocal_leaf = { path = "../leaf" }\n')
    (leaf / "qq.toml").write_text(manifest("leaf", V, {}))
    p.sync(common=V, bridge=V, local_leaf=V)
    forward = seed_copy(p.base / "forward", p.qqc, forward_to=p.qq)
    tools = p.qq, forward
    for tool in tools:
        for cwd in member, ws:
            assert command(p, "why", "local_leaf", cwd=cwd, tool=tool)["path"] == ["bridge", "local_leaf"]
        command(p, "why", "local_leaf", fail="unreachable:local_leaf", tool=tool)

    sections = p.lock.read_text().split("[[pkg]]\n")
    removed, = (part for part in sections if part.startswith('name = "local_leaf"\n'))
    sections.remove(removed)
    p.lock.write_text("[[pkg]]\n".join(sections))
    command(p, "sync", "--locked", cwd=ws, fail="not_locked:local_leaf")
    for tool in tools:
        for cwd in member, ws:
            command(p, "why", "local_leaf", cwd=cwd, fail="not_locked:local_leaf", tool=tool)
    for path in p.registry, p.cache, bridge, leaf:
        path.rename(path.with_name(path.name + "-offline"))
    for tool in tools:
        for cwd in member, ws:
            command(p, "why", "local_leaf", cwd=cwd, cold=True, fail="not_locked:local_leaf", tool=tool)
            assert command(p, "why", "bridge", cwd=cwd, cold=True, tool=tool)["path"] == ["bridge"]
        command(p, "why", "local_leaf", cold=True, fail="not_found:local_leaf", tool=tool)

    member_doc.write_text(declaration.replace("../../bridge", "../../different"))
    for tool in tools:
        for cwd in member, ws:
            command(p, "why", "local_leaf", cwd=cwd, cold=True, fail="not_found:local_leaf", tool=tool)


def why_stale_dev_route(p):
    package(p.registry, "dev_anchor", common=V)
    package(p.registry, "runtime", runtime_mid=V)
    package(p.registry, "runtime_mid", common=V, dev_anchor=V)
    p.select("ws/app", dev_anchor=V, runtime=V)
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "other"]\n')
    other = ws / "other"
    other.mkdir()
    dev = f'[dev-deps]\ndev_anchor = "{V}"\n'
    member = 'name = "other"\n'
    (other / "qq.toml").write_text(member + dev)
    base = p.doc.read_text()
    p.doc.write_text(base + dev)
    p.sync(dev_anchor=V, runtime=V, runtime_mid=V, common=V)
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")

    short = {"ok": True, "path": ["dev_anchor", "common"]}
    alternate = {"ok": True, "path": ["runtime", "runtime_mid", "common"]}
    assert command(p, "why", "common") == short
    stale = dev.replace(f'"{V}"', '"^2.0.0"')
    p.doc.write_text(base + stale)
    assert command(p, "why", "common") == alternate
    assert command(p, "why", "common", cwd=ws) == short
    command(p, "why", "dev_anchor", fail="drift:dev_anchor")
    assert command(p, "why", "dev_anchor", cwd=ws)["path"] == ["dev_anchor"]

    (other / "qq.toml").write_text(member + stale)
    assert command(p, "why", "common", cwd=ws) == alternate
    command(p, "why", "dev_anchor", cwd=ws, fail="drift:dev_anchor")
    command(p, "why", "common", cwd=other, fail="drift:dev_anchor")
    command(p, "why", "runtime_mid", cwd=other, fail="unreachable:runtime_mid")

    (other / "qq.toml").write_text(member + f'[deps]\nruntime = "{V}"\n')
    assert command(p, "why", "dev_anchor", cwd=ws)["path"] == ["runtime", "runtime_mid", "dev_anchor"]
    assert not (other / "qq.lock").exists()


def why_stale_local_route(p):
    p.select("ws/app")
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    for dir, name in (("checkout/driver", "driver"), ("new", "driver"), ("checkout/leaf", "leaf")):
        checkout = p.base / dir
        checkout.mkdir(parents=True)
        extra = '[deps]\nleaf = { path = "../leaf" }\n' if dir == "checkout/driver" else ""
        (checkout / "qq.toml").write_text(manifest(name, V, {}, extra))
        (checkout / "lib.qq").write_text("value() int: 1\n")

    start = p.doc.read_text() + "[dev-deps]\n"

    def declare(spec):
        p.doc.write_text(start + f"driver = {{ {spec} }}\n")

    if os.name == "nt":
        declare('path = "../../checkout/driver"')
    else:
        (p.base / "alias").symlink_to(p.base / "checkout", target_is_directory=True)
        declare('path = "../../alias/driver"')
    p.sync(driver=V, leaf=V)
    pinned = p.lock.read_text()
    (p.base / "checkout" / "driver").rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    expected = {"ok": True, "path": ["driver", "leaf"]}
    for cwd in (p.app, ws):
        assert command(p, "why", "leaf", cwd=cwd, cold=True) == expected
    declare('path = "../.././checkout/driver"')
    assert command(p, "why", "leaf", cold=True) == expected

    declare('path = "../../new"')
    command(p, "sync", "--locked", fail="drift:driver")
    for cwd in (p.app, ws):
        command(p, "why", "leaf", cwd=cwd, cold=True, fail="drift:driver")
    assert p.lock.read_text() == pinned

    # Origin comparisons need no network or cached checkout.
    source = 'source = "path:../checkout/driver"'
    assert pinned.count(source) == 1, pinned
    for origin, valid, changed in (
        ('url:https://example.invalid/old.tgz', 'url = "https://example.invalid/old.tgz"',
         'url = "https://example.invalid/new.tgz"'),
        ('git:https://example.invalid/dep#stable', 'git = "https://example.invalid/dep", rev = "stable"',
         'git = "https://example.invalid/dep", rev = "next"'),
    ):
        p.lock.write_text(pinned.replace(source, f'source = "{origin}"'))
        declare(valid)
        assert command(p, "why", "leaf", cold=True) == expected
        declare(changed)
        command(p, "why", "leaf", cold=True, fail="drift:driver")


def execute(p, cold=False, drift=False):
    before = p.snapshot()
    for tool in p.qq, p.qqc:
        result = subprocess.run([tool, "run", "-t", "interp", "src/main.qq"], cwd=p.app,
                                env=config(p, cold), text=True, capture_output=True, timeout=30)
        if drift:
            assert result.returncode == 1 and "common" in result.stderr, result
            assert "vendor_drift:common" in result.stderr or "sha_mismatch" in result.stderr, result
        else:
            assert result.returncode == 7 and not result.stdout and not result.stderr, result
    assert before == p.snapshot()


def empty_vendor(p):
    p.select("empty")
    paired = seed_copy(p.base / "empty-pair", p.qqc, forward_to=p.qq)
    for tool in p.qq, paired:
        result = command(p, "sync", tool=tool)
        assert result == {"ok": True, "n": 0, "cached": 0, "fetched": 0}, result
        assert not p.lock.exists()
        command(p, "why", "unit", fail="not_found:unit", tool=tool)
        assert command(p, "vendor", tool=tool) == {"ok": True, "n": 0}
        dest = p.app / "vendor"
        assert not p.lock.exists() and dest.is_dir() and list(dest.iterdir()) == []

    for tool in p.qq, paired:
        for section in ("deps", "dev-deps"):
            p.doc.write_text(f'name = "empty"\n[{section}]\nunit = "{V}"\n')
            command(p, "vendor", fail="missing_lock", tool=tool)
            command(p, "why", "unit", fail="missing_lock", tool=tool)

    p.select("workspace/app")
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "tools"]\n')
    tools = ws / "tools"
    tools.mkdir()
    tools_doc = tools / "qq.toml"
    tools_doc.write_text('name = "tools"\n')
    for tool in p.qq, paired:
        for cwd in p.app, ws:
            command(p, "why", "unit", cwd=cwd, fail="not_found:unit", tool=tool)
    tools_doc.write_text(f'name = "tools"\n[dev-deps]\nunit = "{V}"\n')
    for tool in p.qq, paired:
        command(p, "vendor", cwd=p.app, fail="missing_lock", tool=tool)
        command(p, "why", "unit", cwd=p.app, fail="missing_lock", tool=tool)
    tools_doc.write_text('name = "tools"\n[dev-deps]\nunit = { path = "../../absent" }\n')
    for tool in p.qq, paired:
        command(p, "why", "unit", cwd=p.app, fail="missing_lock", tool=tool)


def vendor(p):
    ws = workspace(p)
    p.sync(mid=V, common=V, sibling=V)
    execute(p)
    original = p.doc.read_text()
    p.doc.write_text(manifest("app", V, {"newname": V}))
    command(p, "vendor", fail="not_locked:newname")
    p.doc.write_text(original)
    expected = {"ok": True, "n": 3}
    row = command(p, "vendor")
    if row != expected:
        raise AssertionError(row)
    dest = ws / "vendor"
    assert {entry.name for entry in dest.iterdir()} == {"mid", "common", "sibling"}
    assert not (p.app / "vendor").exists()

    def snapshot():
        return {path.relative_to(dest): (path.stat().st_mtime_ns, path.read_bytes())
                for path in dest.rglob("*") if path.is_file()}

    files = snapshot()
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    execute(p, cold=True)
    assert command(p, "sync", "--locked", cold=True) == dict(expected, cached=3, fetched=0)
    assert command(p, "pkg-verify", cold=True) == expected
    assert command(p, "vendor", cwd=ws, cold=True) == expected
    assert files == snapshot()
    (dest / "common/lib.qq").write_text("value() int: 9\n")
    changed = snapshot()
    execute(p, cold=True, drift=True)
    command(p, "vendor", cold=True, fail="vendor_drift:common")
    assert changed == snapshot()


def shared_pin(p):
    package(p.registry, "mid", common=V)
    p.select("ws/app", mid=V)
    ws = p.app.parent
    (ws / "qq.toml").write_text('[workspace]\nmembers=["app","other"]\n')
    (ws / "other").mkdir()
    (ws / "other/qq.toml").write_text(f'[deps]\nmid="{V}"\n')
    p.lock = ws / "qq.lock"
    p.sync(mid=V, common=V)
    before = p.snapshot()
    for prefix in ("", "common="):
        result = run(p.qq, ["add", prefix + "common@>=1.5.0 <2.0.0"], p.app, p.config)
        assert result.returncode == 1 and json.loads(result.stdout)["err"] == "no_range:common", result
        assert before == p.snapshot()
    command(p, "vendor")
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    # Exposing an already reachable package does not require a registry fetch.
    for args in (["--dry-run"], []):
        added = run(p.qq, ["add", f"common@>={V} <2.0.0", *args], p.app, config(p, True))
        assert added.returncode == 0 and not added.stderr, added
        assert json.loads(added.stdout)["pkgs"][0]["ver"] == V, added
        if args:
            assert before == p.snapshot()
    p.expect_lock(mid=V, common=V)


def aliases(p):
    # Named copies can drift independently even when their source hashes match.
    p.select(first=V, second=V)
    source = f'{{path="../registry/pkgs/common-{V}"}}'
    p.doc.write_text(f'[deps]\nfirst={source}\nsecond={source}\n')
    p.sync(first=V, second=V)
    row = command(p, "vendor")
    if row["n"] != 2:
        raise AssertionError(row)
    (p.app / "vendor/second/lib.qq").write_text("value() int: 9\n")
    command(p, "list", fail="vendor_drift:second")
    command(p, "info", "second", fail="vendor_drift:second")


def workspace_output(p):
    # Build from a member whose local dependency contains the workspace.
    for relative, allowed in (("suite", False), ("ignored/target/suite", True)):
        p.select(f"{relative}/app")
        ws = p.app.parent
        library = ws.parent.parent if allowed else ws
        source = p.app.relative_to(library)
        p.lock = ws / "qq.lock"
        p.config.update(QQ_CACHE=str(p.base / "outside-cache"), QQ_CACHE_DIR=str(p.base / "outside-checks"))
        workspace = '[workspace]\nmembers=["app"]\n'
        if library != ws:
            ws.joinpath("qq.toml").write_text(workspace)
        library.joinpath("qq.toml").write_text(manifest("suite", V, {}, workspace if library == ws else ""))
        (p.app / "src/main.qq").write_text("main() int: 0\n")
        dep = "/".join([".."] * len(source.parts))
        p.doc.write_text(manifest("app", V, {"common": V}) + f'suite={{path="{dep}"}}\n')
        p.sync(common=V, suite=V)
        if not allowed:
            command(p, "vendor", cwd=p.app / "src", fail="vendor_inside_source:suite")
            assert not (ws / "vendor").exists()
        else:
            for _ in range(2):
                assert command(p, "vendor", cwd=p.app / "src") == {"ok": True, "n": 2}
            assert {entry.name for entry in (ws / "vendor").iterdir()} == {"common", "suite"}
        command(p, "sync", "--locked", cwd=p.app / "src")


def cache_output(p):
    p.select()
    p.doc.write_text('[deps]\nunits={path="../units"}\n')
    (p.app / "src/main.qq").write_text("import units\nmain() int: units.value()\n")
    units = p.base / "units"
    units.mkdir()
    (units / "qq.toml").write_text(manifest("units", V, {}))
    (units / "lib.qq").write_text("value() int: 9\n")
    for cache, error in (
        (str(units / ".cache"), "cache_inside_source"),
        (f"{units}/target//../leak", f"not_dir:{(units / 'target').as_posix()}"),
        (f"{units}/.git///./../leak", f"not_dir:{(units / '.git').as_posix()}"),
        ("../units/targeted/cache", "cache_inside_source"),
    ):
        p.config["QQ_CACHE"] = cache
        p.cmd("sync", fail=error)
        assert not (p.app / cache).exists()
    for name in ("target", ".git", "targeted", "leak"):
        assert not (units / name).exists()
    sibling = p.base / "units-sibling"
    p.config["QQ_CACHE"] = f"{sibling}/missing/../cache"
    error = f"not_dir:{(sibling / 'missing').as_posix()}"
    command(p, "cache", "dir", fail=error)
    p.cmd("sync", fail=error)
    assert not sibling.exists()
    (sibling / "anchor").mkdir(parents=True)
    p.config["QQ_CACHE"] = f"{sibling}/anchor//../cache"
    p.sync(units=V)
    assert (sibling / "cache/sha256").is_dir()
    old = p.lock.read_bytes()
    p.config["QQ_CACHE"] = str(units / "target/cache")
    p.sync(units=V)
    assert p.lock.read_bytes() == old
    assert (units / "target/cache/sha256").is_dir()
    p.config["QQ_CACHE"] = f"{units}/target//../leak"
    p.cmd("sync", fail="cache_inside_source")
    assert not (units / "leak").exists()


def cache_pinned(p):
    p.select(common=V)
    p.sync(common=V)
    p.registry.rename(p.base / "offline")
    p.config["QQ_CACHE"] = f"{p.app}/src//../cache"
    p.sync(common=V)
    p.check()
    p.config["QQ_CACHE"] = "cache"
    p.check()
    src = p.app / "src"
    before = p.snapshot()
    pin, = (p.cache / "sha256").iterdir()
    for empty_base in (False, True):
        cache = src / "cache"
        if empty_base:
            (cache / "sha256").mkdir(parents=True)
        expected = f"missing:{(cache / 'sha256' / pin.name).as_posix()}" if empty_base else "cache_missing"
        command(p, "sync", "--locked", cwd=src, fail=expected)
        for tool in p.qq, p.qqc:
            result = run(tool, ("check", "main.qq"), src, p.config)
            assert result.returncode == 1 and not result.stderr, result
            message = json.loads(result.stdout)["errors"][0]["msg"]
            prefix, _, path_and_hint = message.partition("Searched package cache ")
            assert "cache_missing" in prefix and path_and_hint, result
            reported, length = json.JSONDecoder().raw_decode(path_and_hint)
            if os.name == "nt":
                reported = reported.removeprefix("\\\\?\\")
            assert Path(reported) == cache, result
            assert path_and_hint[length:] == ". Use an absolute QQ_CACHE when switching directories.", result
        assert cache.exists() == empty_base
    p.config["QQ_CACHE"] = str(p.cache)
    for tool in p.qq, p.qqc:
        result = run(tool, ("check", "main.qq"), src, p.config)
        assert result.returncode == 0 and not result.stderr, result
    assert p.snapshot() == before
    if os.name != "nt":
        alias = p.base / "linked-cache"
        alias.symlink_to(p.cache, target_is_directory=True)
        p.config["QQ_CACHE"] = str(alias)
        command(p, "sync", fail=f"symlink:{alias}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    if not __debug__:
        parser.error("package vendor checks require Python assertions")
    cases = (empty_vendor, why, why_unlocked_target, why_transitive_unlocked_target, why_stale_dev_route,
             why_stale_local_route, check_live_routes, check_offline_path_alias, vendor, shared_pin, aliases,
             workspace_output, cache_output, cache_pinned)
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="qq-vendor-") as d:
            project = Project(Path(d).resolve(), args.qq.resolve(), args.qqc.resolve())
            args_for_case = (command,) if case in (check_live_routes, check_offline_path_alias) else ()
            case(project, *args_for_case)
        print(case.__name__.removeprefix("check_"), "PASS")


if __name__ == "__main__":
    main()
