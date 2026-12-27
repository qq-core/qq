"""Exercise live and recorded routes to the same pinned dependencies."""

from seed_fixture import seed_copy
from test_pkg_mvs import V, manifest, package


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
    assert command(p, "vendor") == {"ok": True, "n": 5}
    p.registry.rename(p.base / "offline-registry")
    p.cache.rename(p.base / "offline-cache")
    paired = seed_copy(p.base / "live-pair", p.qqc, forward_to=p.qq)
    tools = p.qq, paired

    def paths(*dirs):
        return [command(p, "why", "unit", cwd=cwd, tool=tool)["path"]
                for tool in tools for cwd in dirs]

    assert paths(p.app, ws) == [["bridge", "unit"], ["unit"]] * 2
    member_doc.write_text(changed)
    alternate = paths(p.app, ws)
    assert alternate == [["backup", "hop", "unit"]] * 4, alternate
    for tool in tools:
        command(p, "why", "unit", cwd=member, fail="drift:unit", tool=tool)

    # A live parent checks its path child. An unavailable parent uses the recorded chain.
    p.doc.write_text(app + through_relay)
    for tool in tools:
        command(p, "why", "unit", fail="drift:bridge", tool=tool)
    relay.rename(p.base / "offline-relay")
    # The recorded route remains usable if the same pin also has a stale live route.
    for deps in through_relay, bridge + through_relay:
        p.doc.write_text(app + deps)
        assert paths(p.app, ws) == [["relay", "bridge", "unit"]] * 4
    member_doc.write_text(live)
    assert paths(p.app, ws) == [["bridge", "unit"], ["unit"]] * 2
    assert not p.cache.exists()
