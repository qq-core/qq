#!/usr/bin/env python3
"""Check member-specific dependency chains and replay vendored locks in both compilers."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from pkg_mvs_fixture import ROOT, V, Project, manifest, package, run
from pkg_vendor_cases import cache_output, cache_pinned, check_local_order, command, config, workspace_output
from pkg_vendor_local import (
    ITEM, replay_types,
    check_local_alias_prefix,
    check_local_outer,
    check_local_standalone,
    check_local_types,
    check_local_nested_types,
    check_local_workspace,
    check_local_workspace_alias,
    check_local_direct_enclosed,
    check_local_workspace_enclosed,
    check_local_workspace_nested,
    check_local_workspace_nested_alias,
    check_local_workspace_reentry,
    check_local_workspace_reentry_alias,
)
from pkg_why_live_fixture import check_live_new_edge, check_live_routes, check_offline_path_alias
from seed_fixture import seed_copy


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


def expect_path(p, path, **options):
    row = command(p, "why", path[-1], **options)
    if row != {"ok": True, "path": path}:
        raise AssertionError(("dependency path", options, path, row))


def why(p):
    ws = workspace(p)
    # Checkouts can disappear after sync. Explanations use only declarations and pins.
    p.doc.write_text(p.doc.read_text().replace(f'"{V}"', f'{{ path = "../../registry/pkgs/mid-{V}" }}'))
    p.sync(mid=V, common=V, sibling=V)
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    expected = ["mid", "common"]
    expect_path(p, expected, cwd=p.app / "src")
    expect_path(p, ["common"], cwd=ws)
    expect_path(p, ["sibling"], cwd=ws / "other")
    command(p, "why", "sibling", fail="unreachable:sibling")
    command(p, "why", "absent", fail="not_found:absent")
    (ws / "other/qq.toml").write_text('name = "other"\n[dev-deps]\ngone = { path = "../gone" }\n')
    expect_path(p, expected)
    result = subprocess.run([p.qq, "why", "common"], cwd=p.app, env=p.config,
                            capture_output=True, text=True, timeout=30)
    if result.returncode or result.stdout != "mid -> common\n" or result.stderr:
        raise AssertionError(("plain why output", result))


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
        expect_path(p, ["common"], cwd=ws, tool=tool)
    offline_registry.rename(p.registry)
    offline_cache.rename(p.cache)
    offline_local.rename(local)
    p.sync(mid=V, common=V, sibling=V, local=V, extra_dev=V)
    for tool in tools:
        expect_path(p, ["local"], cwd=ws, tool=tool)
        expect_path(p, ["extra_dev"], cwd=member, tool=tool)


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
            expect_path(p, ["bridge", "local_leaf"], cwd=cwd, tool=tool)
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
            expect_path(p, ["bridge"], cwd=cwd, cold=True, tool=tool)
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

    short = ["dev_anchor", "common"]
    alternate = ["runtime", "runtime_mid", "common"]
    expect_path(p, short)
    stale = dev.replace(f'"{V}"', '"^2.0.0"')
    p.doc.write_text(base + stale)
    expect_path(p, alternate)
    expect_path(p, short, cwd=ws)
    command(p, "why", "dev_anchor", fail="drift:dev_anchor")
    expect_path(p, ["dev_anchor"], cwd=ws)

    (other / "qq.toml").write_text(member + stale)
    expect_path(p, alternate, cwd=ws)
    command(p, "why", "dev_anchor", cwd=ws, fail="drift:dev_anchor")
    command(p, "why", "common", cwd=other, fail="drift:dev_anchor")
    command(p, "why", "runtime_mid", cwd=other, fail="unreachable:runtime_mid")

    (other / "qq.toml").write_text(member + f'[deps]\nruntime = "{V}"\n')
    expect_path(p, ["runtime", "runtime_mid", "dev_anchor"], cwd=ws)
    if (other / "qq.lock").exists():
        raise AssertionError(("unexpected member lock", other))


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
    expected = ["driver", "leaf"]
    for cwd in (p.app, ws):
        expect_path(p, expected, cwd=cwd, cold=True)
    declare('path = "../.././checkout/driver"')
    expect_path(p, expected, cold=True)

    declare('path = "../../new"')
    command(p, "sync", "--locked", fail="drift:driver")
    for cwd in (p.app, ws):
        command(p, "why", "leaf", cwd=cwd, cold=True, fail="drift:driver")
    if p.lock.read_text() != pinned:
        raise AssertionError(("changed local route rewrote the lock", p.lock))

    # Origin comparisons need no network or cached checkout.
    source = 'source = "path:../checkout/driver"'
    if pinned.count(source) != 1:
        raise AssertionError(("expected one driver pin", source, pinned))
    for origin, valid, changed in (
        ('url:https://example.invalid/old.tgz', 'url = "https://example.invalid/old.tgz"',
         'url = "https://example.invalid/new.tgz"'),
        ('git:https://example.invalid/dep#stable', 'git = "https://example.invalid/dep", rev = "stable"',
         'git = "https://example.invalid/dep", rev = "next"'),
    ):
        p.lock.write_text(pinned.replace(source, f'source = "{origin}"'))
        declare(valid)
        expect_path(p, expected, cold=True)
        declare(changed)
        command(p, "why", "leaf", cold=True, fail="drift:driver")


def execute(p, cold=False, drift=False):
    before = p.snapshot()
    for tool in p.qq, p.qqc:
        result = subprocess.run([tool, "run", "-t", "interp", "src/main.qq"], cwd=p.app,
                                env=config(p, cold), text=True, capture_output=True, timeout=30)
        if drift:
            if result.returncode != 1 or "common" not in result.stderr:
                raise AssertionError(("expected a common package error", result))
            if "vendor_drift:common" not in result.stderr and "sha_mismatch" not in result.stderr:
                raise AssertionError(("expected a vendor checksum error", result))
        else:
            if result.returncode != 7 or result.stdout or result.stderr:
                raise AssertionError(("vendored program", result))
    if before != p.snapshot():
        raise AssertionError("running the program rewrote the manifest or lock")


def empty_vendor(p):
    p.select("empty")
    paired = seed_copy(p.base / "empty-pair", p.qqc, forward_to=p.qq)
    for tool in p.qq, paired:
        result = command(p, "sync", tool=tool)
        if result != {"ok": True, "n": 0, "cached": 0, "fetched": 0}:
            raise AssertionError(("empty sync", tool, result))
        if p.lock.exists():
            raise AssertionError(("empty sync created a lock", tool, p.lock))
        command(p, "why", "unit", fail="not_found:unit", tool=tool)
        row = command(p, "vendor", tool=tool)
        if row != {"ok": True, "n": 0}:
            raise AssertionError(("empty vendor", tool, row))
        dest = p.app / "vendor"
        if p.lock.exists() or not dest.is_dir() or any(dest.iterdir()):
            raise AssertionError(("expected only an empty vendor directory", tool, dest))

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
    entries = {entry.name for entry in dest.iterdir()}
    if entries != {"mid", "common", "sibling"}:
        raise AssertionError(("workspace vendor contents", entries))
    if (p.app / "vendor").exists():
        raise AssertionError(("unexpected member vendor directory", p.app))

    def snapshot():
        return {path.relative_to(dest): (path.stat().st_mtime_ns, path.read_bytes())
                for path in dest.rglob("*") if path.is_file()}

    files = snapshot()
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    execute(p, cold=True)
    row = command(p, "sync", "--locked", cold=True)
    if row != dict(expected, cached=3, fetched=0):
        raise AssertionError(("offline locked sync", row))
    row = command(p, "pkg-verify", cold=True)
    if row != expected:
        raise AssertionError(("offline verification", row))
    row = command(p, "vendor", cwd=ws, cold=True)
    if row != expected:
        raise AssertionError(("repeated vendor", row))
    if files != snapshot():
        raise AssertionError("offline replay changed the vendor tree")
    (dest / "common/lib.qq").write_text("value() int: 9\n")
    changed = snapshot()
    execute(p, cold=True, drift=True)
    command(p, "vendor", cold=True, fail="vendor_drift:common")
    if changed != snapshot():
        raise AssertionError("rejected vendor command changed the vendor tree")


def recovered_pin(p):
    # Only the surviving peer's leaf requires a replacement for the missing pin.
    p.select(common=V)
    p.sync(common=V)
    p.cache.rename(p.base / "old-cache")
    pkgs = p.registry / "pkgs"
    (pkgs / f"common-{V}").rename(p.base / "old-common")
    mid, bounds = "1.1.0", "^1.0.0"
    package(p.registry, "east", west=mid, bridge=V, leaf=mid)
    package(p.registry, "west", east=mid, bridge=V)
    package(p.registry, "bridge", common=bounds, leaf=bounds)
    package(p.registry, "leaf", common="1.5.0")
    for name in ("east", "west", "leaf"):
        package(p.registry, name, mid)
    for name, child in (("west", "bridge"), ("bridge", "common")):
        (pkgs / f"{name}-{V}/lib.qq").write_text(f"import {child}\nvalue() int: {child}.value()\n")
    (pkgs / "common-1.5.0/lib.qq").write_text("value() int: 7\n")
    p.select(east=bounds, west=bounds)
    (p.app / "src/main.qq").write_text("import west\nmain() int: west.value()\n")
    p.sync(east=mid, west=V, bridge=V, leaf=V, common="1.5.0")
    command(p, "vendor")
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    expect_path(p, ["west", "bridge", "common"], cold=True)
    row = command(p, "sync", "--locked", cold=True)
    if row != {"ok": True, "n": 5, "cached": 5, "fetched": 0}:
        raise AssertionError(("offline sync after replacing the missing pin", row))
    execute(p, cold=True)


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
        if result.returncode != 1 or result.stderr or json.loads(result.stdout).get("err") != "no_range:common":
            raise AssertionError(("unsatisfied shared pin", result))
        if before != p.snapshot():
            raise AssertionError("rejected add rewrote the manifest or lock")
    command(p, "vendor")
    p.registry.rename(p.base / "offline")
    p.cache.rename(p.base / "previous")
    # Exposing an already reachable package does not require a registry fetch.
    for args in (["--dry-run"], []):
        added = run(p.qq, ["add", f"common@>={V} <2.0.0", *args], p.app, config(p, True))
        if added.returncode or added.stderr:
            raise AssertionError(("offline add", added))
        if json.loads(added.stdout)["pkgs"][0]["ver"] != V:
            raise AssertionError(("offline add changed the shared pin", V, added))
        if args and before != p.snapshot():
            raise AssertionError("dry run rewrote the manifest or lock")
    p.expect_lock(mid=V, common=V)


def check_local_direct_types(p):
    check_local_types(p, workspace=False)


def check_local_nested_detour(p):
    check_local_nested_types(p, alias="../outer/inside/..")


def check_local_inside_detour(p):
    p.select()
    outer = p.base / "tree/units"
    inside = outer / "src/inside"
    inside.mkdir(parents=True)
    (outer / "qq.toml").write_text(manifest("units", V, {}))
    (inside / "qq.toml").write_text(manifest("inside", V, {}))
    (inside / "lib.qq").write_text(ITEM)
    p.doc.write_text(p.doc.read_text() + '[deps]\nvia={path="../tree/units/src/.."}\n'
                     'a={path="../tree/./units"}\nwhole={path="../tree/units"}\n'
                     'child={path="../tree/units/src/inside/../inside"}\n')
    p.sync(via=V, a=V, child=V, whole=V)
    replay_types(p, (outer.parent,), tuple((f"import {alias}/inside/lib as left\nimport child", "child", 17, ())
                                      for alias in ("a", "via", "whole")))


def check_local_missing_detour(p):
    # Once via disappears, the lock cannot prove that via/.. meant found.
    p.select()
    found, other = p.base / "found", p.base / "other"
    for base in (found, other):
        unit = base / "units"
        unit.mkdir(parents=True)
        (unit / "lib.qq").write_text(ITEM)
        (unit / "qq.toml").write_text(manifest("units", V, {}))
    (other / "hop").mkdir()
    (found / "via").symlink_to("../other/hop", target_is_directory=True)
    p.doc.write_text(p.doc.read_text() + '[deps]\nleft={path="../found/units"}\nright={path="../found/via/../units"}\n')
    p.sync(left=V, right=V)
    replay_types(p, (found, other), (("import left\nimport right", "right", 1, ("E116",)),))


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


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    live = (check_live_routes, check_live_new_edge, check_offline_path_alias)
    local = (check_local_workspace, check_local_workspace_reentry, check_local_workspace_nested,
             check_local_workspace_enclosed, check_local_direct_enclosed, check_local_outer, check_local_standalone,
             check_local_types, check_local_direct_types, check_local_nested_types,
             check_local_nested_detour, check_local_inside_detour)
    if os.name == "posix":
        local += (check_local_alias_prefix, check_local_workspace_alias, check_local_workspace_reentry_alias,
                  check_local_workspace_nested_alias, check_local_missing_detour, check_local_order)
    cases = (empty_vendor, why, why_unlocked_target, why_transitive_unlocked_target, why_stale_dev_route,
             why_stale_local_route, *live, vendor, recovered_pin,
             shared_pin, aliases, workspace_output, cache_output, cache_pinned,
             *local)
    for case in cases:
        with tempfile.TemporaryDirectory(prefix="qq-vendor-") as d:
            project = Project(Path(d).resolve(), args.qq.resolve(), args.qqc.resolve())
            args_for_case = (command,) if case in live else ()
            case(project, *args_for_case)
        print(case.__name__.removeprefix("check_"), "PASS")


if __name__ == "__main__":
    main()
