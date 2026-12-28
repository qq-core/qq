"""Exercise live and recorded routes to the same pinned dependencies."""

import os

from pkg_mvs_fixture import V, manifest, package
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
    for folder in other, bridge, leaf:
        folder.mkdir(parents=True)
    alias.symlink_to(leaf.parent, target_is_directory=True)
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["app", "other"]\n')
    p.doc.write_text(p.doc.read_text() + '[dev-deps]\nbridge = { path = "../../bridge" }\n')
    (other / "qq.toml").write_text('[deps]\nleaf = { path = "../../real/leaf" }\n')
    edge = '[deps]\nleaf = { path = "../alias/leaf" }\n'
    (bridge / "qq.toml").write_text(manifest("bridge", V, {}, edge))
    (leaf / "qq.toml").write_text(manifest("leaf", V, {}))
    for checkout in bridge, leaf:
        (checkout / "lib.qq").write_text("value() int: 1\n")
    p.sync(bridge=V, leaf=V)
    lock = p.lock.read_text()
    if 'source = "path:../real/leaf"' not in lock:
        raise AssertionError(("missing canonical leaf pin", lock))
    paired = seed_copy(p.base / "offline-pair", p.qqc, forward_to=p.qq)
    tools = p.qq, paired
    expected = {"ok": True, "path": ["bridge", "leaf"]}
    for tool in tools:
        row = command(p, "why", "leaf", tool=tool)
        if row != expected:
            raise AssertionError(("online member route", tool, row))
    p.cache.rename(p.base / "offline-cache")
    leaf.rename(p.base / "offline-leaf")
    for tool in tools:
        row = command(p, "why", "leaf", tool=tool)
        if row != expected:
            raise AssertionError(("offline member route", tool, row))
        row = command(p, "why", "leaf", cwd=ws, tool=tool)
        if row["path"] != ["leaf"]:
            raise AssertionError(("offline workspace route", tool, row))

    changed = p.base / "other-location"
    changed.mkdir()
    alias.unlink()
    alias.symlink_to(changed, target_is_directory=True)
    for tool in tools:
        command(p, "why", "leaf", fail="drift:bridge", tool=tool)

    (p.base / "offline-leaf").rename(leaf)
    terminal = p.base / "terminal"
    terminal.symlink_to(leaf, target_is_directory=True)
    (bridge / "qq.toml").write_text(manifest("bridge", V, {}, edge.replace("alias/leaf", "terminal")))
    for tool in tools:
        command(p, "why", "leaf", fail="drift:bridge", tool=tool)
    if p.cache.exists():
        raise AssertionError(("why recreated the offline cache", p.cache))
