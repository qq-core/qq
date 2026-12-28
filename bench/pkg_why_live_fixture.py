"""Exercise live and recorded routes to the same pinned dependencies."""

import json
import os

from pkg_mvs_fixture import V, manifest, package, run
from seed_fixture import seed_copy


def check_live_routes(p, command):
    package(p.registry, "unit")
    package(p.registry, "unit", "2.0.0")
    package(p.registry, "hop", unit=V)
    package(p.registry, "backup", hop=V)
    p.select("ws/app")
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "tools"]\n')
    member = ws / "tools"
    relay = p.base / "relay"
    for checkout in member, relay:
        checkout.mkdir()
        (checkout / "lib.qq").write_text("value() int: 1\n")
    member_doc = member / "qq.toml"
    live = manifest("tools", V, {"unit": V})
    changed = manifest("tools", V, {"unit": "2.0.0"})
    member_doc.write_text(live)
    (relay / "qq.toml").write_text(
        manifest("relay", V, {}, '[deps]\nbridge = { path = "../ws/tools" }\n'))
    app = p.doc.read_text() + "[dev-deps]\n"
    bridge = 'bridge = { path = "../tools" }\n'
    through_relay = 'relay = { path = "../../relay" }\n'
    backup = f'backup = "{V}"\n'
    p.doc.write_text(app + bridge + through_relay + backup)
    p.sync(bridge=V, relay=V, backup=V, hop=V, unit=V)
    row = command(p, "vendor")
    if row != {"ok": True, "n": 5}:
        raise AssertionError(("live route vendor", row))
    p.registry.rename(p.base / "offline-registry")
    p.cache.rename(p.base / "offline-cache")
    paired = seed_copy(p.base / "live-pair", p.qqc, forward_to=p.qq)
    tools = p.qq, paired

    def expect_paths(app_path, workspace_path):
        for tool in tools:
            for cwd, expected in ((p.app, app_path), (ws, workspace_path)):
                row = command(p, "why", "unit", cwd=cwd, tool=tool)
                if row.get("path") != expected:
                    raise AssertionError(("why unit", tool, cwd, expected, row))

    expect_paths(["bridge", "unit"], ["unit"])
    # A new dependency has neither an edge nor a row. Ignore the live package's own test inputs.
    new_edges = 'leaf = { path = "../leaf" }\nzlib = "^1.0.0"\n[dev-deps]\nlocal_test = "1.0.0"\n'
    member_doc.write_text(changed + new_edges)
    for tool in tools:
        for name in ("leaf", "zlib"):
            command(p, "why", name, fail=f"not_locked:{name}", tool=tool)
        command(p, "why", "local_test", fail="not_found:local_test", tool=tool)
        command(p, "why", "local_test", cwd=member, fail="not_locked:local_test", tool=tool)
    member_doc.write_text(changed)
    alternate = ["backup", "hop", "unit"]
    expect_paths(alternate, alternate)
    for tool in tools:
        command(p, "why", "unit", cwd=member, fail="drift:unit", tool=tool)

    # A live parent checks its path child. An unavailable parent uses the recorded chain.
    p.doc.write_text(app + through_relay)
    for tool in tools:
        command(p, "why", "unit", fail="drift:bridge", tool=tool)
    relay.rename(p.base / "offline-relay")
    # The recorded route remains usable if the same pin also has a stale live route.
    recorded = ["relay", "bridge", "unit"]
    for deps in through_relay, bridge + through_relay:
        p.doc.write_text(app + deps)
        expect_paths(recorded, recorded)
    member_doc.write_text(live)
    expect_paths(["bridge", "unit"], ["unit"])
    if p.cache.exists():
        raise AssertionError(("why recreated the offline cache", p.cache))


def check_offline_path_alias(p, command):
    if os.name == "nt":
        return
    p.select("ws/app")
    ws = p.app.parent
    p.lock = ws / "qq.lock"
    other = ws / "other"
    bridge = p.base / "bridge"
    leaf = p.base / "real/leaf"
    alias = p.base / "alias"
    detour = leaf.parent / "step"
    anchor = p.base / "anchor"
    for folder in other, bridge, leaf, detour, anchor:
        folder.mkdir(parents=True)
    alias.symlink_to(anchor / "../real", target_is_directory=True)
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "other"]\n')
    p.doc.write_text(p.doc.read_text() + '[dev-deps]\nbridge = { path = "../../bridge" }\n')
    direct = other / "qq.toml"
    via_alias = '[deps]\nleaf = { path = "../../alias/step/../leaf" }\n'
    direct.write_text(via_alias)
    edge = '[deps]\nleaf = { path = "../alias/leaf" }\n'
    (bridge / "qq.toml").write_text(manifest("bridge", V, {}, edge))
    (leaf / "qq.toml").write_text(manifest("leaf", V, {"common": V}))
    (other / "main.qq").write_text("import common\nmain() int: common.value()\n")
    for checkout in bridge, leaf:
        (checkout / "lib.qq").write_text("value() int: 1\n")
    p.sync(bridge=V, leaf=V, common=V)
    command(p, "vendor")
    p.registry.rename(p.base / "offline-registry")
    p.cache.rename(p.base / "offline-cache")
    lock = p.lock.read_text()
    if 'source = "path:../real/leaf"' not in lock:
        raise AssertionError(("missing canonical leaf pin", lock))
    paired = seed_copy(p.base / "offline-pair", p.qqc, forward_to=p.qq)
    tools = p.qq, paired
    expected = {"ok": True, "path": ["bridge", "leaf"]}

    # Only check goes through each compiler's own loader. Import the vendored child directly.
    def check_child(visible):
        for tool in p.qq, p.qqc:
            result = run(tool, ("check", "--no-cache", "main.qq"), other, p.config)
            if result.returncode != int(not visible) or result.stderr:
                raise AssertionError((direct.read_text(), result))
            row = json.loads(result.stdout)
            if row["ok"] != visible:
                raise AssertionError((direct.read_text(), tool, row))
            if not visible and (row["errors"][0]["code"] != "E108" or "common" not in row["errors"][0]["msg"]):
                raise AssertionError((direct.read_text(), tool, row))

    check_child(True)
    for tool in tools:
        row = command(p, "why", "leaf", tool=tool)
        if row != expected:
            raise AssertionError(("online member route", tool, row))
    # An invalid direct route must not hide a working path through another member.
    terminal = p.base / "terminal"
    terminal.symlink_to(leaf, target_is_directory=True)
    for path, error in (("terminal", "symlink"), ("missing/../real/leaf", "missing")):
        direct.write_text(via_alias.replace("alias/step/../leaf", path))
        check_child(False)
        for tool in tools:
            command(p, "sync", "--locked", fail=f"{error}:{other}/../../{path}", tool=tool)
            command(p, "why", "leaf", cwd=other, fail="drift:leaf", tool=tool)
            row = command(p, "why", "leaf", cwd=ws, tool=tool)
            if row != expected:
                raise AssertionError(("alternate member route", tool, row))
    # The original spelling was valid at sync. The lock records only the canonical leaf.
    direct.write_text(via_alias)
    leaf.rename(p.base / "offline-leaf")
    check_child(True)
    detour.rename(p.base / "offline-step")
    check_child(True)
    for tool in tools:
        row = command(p, "why", "leaf", tool=tool)
        if row != expected:
            raise AssertionError(("offline member route", tool, row))
        row = command(p, "why", "leaf", cwd=ws, tool=tool)
        if row["path"] != ["leaf"]:
            raise AssertionError(("offline workspace route", tool, row))
    direct.write_text(via_alias.replace("alias/step/../leaf", "alias//leaf/"))
    check_child(True)
    for tool in tools:
        row = command(p, "why", "leaf", cwd=other, tool=tool)
        if row["path"] != ["leaf"]:
            raise AssertionError(("offline folder spelling", tool, row))
    # An absent parent may come back. An existing file cannot supply a directory.
    detour.write_text("file\n")
    direct.write_text(via_alias)
    check_child(False)
    for tool in tools:
        command(p, "why", "leaf", cwd=other, fail="drift:leaf", tool=tool)

    # A broken alias cannot stand in for a missing directory, even before "..".
    detour.unlink()
    direct.write_text(via_alias.replace("alias/step/../leaf", "alias/../real/leaf"))
    check_child(True)
    anchor.rmdir()
    for blocked in False, True:
        if blocked:
            anchor.write_text("file\n")
        check_child(False)
        for tool in tools:
            command(p, "why", "leaf", cwd=other, fail="drift:leaf", tool=tool)

    changed = p.base / "other-location"
    changed.mkdir()
    alias.unlink()
    alias.symlink_to(changed, target_is_directory=True)
    for tool in tools:
        command(p, "why", "leaf", fail="drift:bridge", tool=tool)

    (p.base / "offline-leaf").rename(leaf)
    (bridge / "qq.toml").write_text(manifest("bridge", V, {}, edge.replace("alias/leaf", "terminal")))
    for tool in tools:
        command(p, "why", "leaf", fail="drift:bridge", tool=tool)
    if p.cache.exists():
        raise AssertionError(("why recreated the offline cache", p.cache))
