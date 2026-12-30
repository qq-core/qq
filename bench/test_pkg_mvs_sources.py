"""Check source conflicts across independent and shared parent orders."""
import json
import os
import subprocess
import tomllib

from pkg_mvs_fixture import ArchiveSources, Project, ROOT, V, manifest, package

MID, RANGE = "1.1.0", "^1.0.0"


def scoped_source_replay(p):
    fixture = ROOT / "selfhost/src/pkg_mvs_peer_replay_test.qq"
    result = subprocess.run([str(p.qq), "test", "-t", "interp", "--json", str(fixture)],
                            cwd=ROOT / "selfhost", text=True, capture_output=True, timeout=60, check=False)
    if result.returncode or result.stderr or json.loads(result.stdout)["passed"] != 10:
        raise AssertionError((result.stdout, result.stderr))
    if os.name != "posix":
        return
    sources = ArchiveSources(p.base)
    sources.write("snapshot-left", "snapshot")
    sources.write("snapshot-right", "snapshot", branch=MID)
    sources.write("unison-left", "unison")
    sources.write("unison-right", "unison", anchor=MID)
    sources.write("spare", "spare")

    for name in ("anchor", "branch", "carrier", "driver", "relay", "router"):
        for version in (V, MID):
            package(p.registry, name, version)

    def edges(name, version, **deps):
        versions = {key: req for key, req in deps.items() if not req.startswith("https://")}
        urls = {key: req for key, req in deps.items() if key not in versions}
        doc = manifest(name, version, versions, urls=urls)
        (p.registry / f"pkgs/{name}-{version}/qq.toml").write_text(doc)

    def resolve(label, roots, expected, fixed, *requests):
        p.select(label, **roots)
        sources.attach(p)
        p.sync_checked(**expected, **dict.fromkeys(fixed, V))
        p.cmd("pkg-verify")
        rows = {row["name"]: row["source"] for row in tomllib.loads(p.lock.read_text())["pkg"]}
        for name, source in fixed.items():
            if rows[name] != "url:" + sources.url(source):
                raise AssertionError((name, rows[name]))
        sources.expect(*requests)

    edges("branch", V, snapshot=sources.url("snapshot-left"))
    edges("carrier", V, snapshot=sources.url("snapshot-right"))
    edges("anchor", V, unison=sources.url("unison-left"))
    edges("driver", V, unison=sources.url("unison-right"))
    edges("relay", V, router=MID)
    roots = dict(anchor=RANGE, branch=RANGE, carrier=V, driver=V, relay=RANGE, router=RANGE)
    expected = dict(anchor=MID, branch=MID, carrier=V, driver=V, relay=V, router=MID)
    # Both collisions require different choices from the same saved round.
    resolve("independent", roots, expected, dict(snapshot="snapshot-right", unison="unison-right"),
            "snapshot-left", "snapshot-right", "unison-left", "unison-right")

    # The next collision can appear only after the chosen branch has changed.
    sources.write("unison-left", "unison", anchor=MID)
    sources.write("unison-right", "unison")
    edges("anchor", V, unison=sources.url("unison-right"))
    edges("branch", MID, unison=sources.url("unison-left"))
    del roots["driver"], expected["driver"]
    resolve("shared", roots, expected, dict(snapshot="snapshot-right", unison="unison-left"),
            "snapshot-left", "snapshot-right", "unison-left", "unison-right")

    # The first inner trial restores the older branch and rediscovers the
    # outer conflict. The next inner trial must still get its turn.
    sources.write("snapshot-nested", "snapshot", abranch=MID)
    sources.write("unison-nested", "unison", zzanchor=MID)
    sources.write("bridge", "bridge", urls={"unison": sources.url("unison-nested")})
    for name in ("abranch", "zzanchor"):
        for version in (V, MID):
            package(p.registry, name, version)
    edges("abranch", V, snapshot=sources.url("snapshot-left"))
    edges("abranch", MID, bridge=sources.url("bridge"))
    edges("carrier", V, snapshot=sources.url("snapshot-nested"))
    edges("zzanchor", V, unison=sources.url("unison-right"))
    resolve("return-to-outer", dict(abranch=RANGE, zzanchor=RANGE, carrier=V, relay=RANGE, router=RANGE),
            dict(abranch=MID, zzanchor=MID, carrier=V, relay=V, router=MID),
            dict(snapshot="snapshot-nested", unison="unison-nested", bridge="bridge"),
            "snapshot-left", "snapshot-nested", "unison-right", "unison-nested", "bridge")
    edges("carrier", V, snapshot=sources.url("snapshot-right"))

    # With no prior version change, the current order supplies the retry base.
    edges("branch", MID)
    resolve("first-dispute", dict(branch=RANGE, carrier=V), dict(branch=MID, carrier=V),
            dict(snapshot="snapshot-right"), "snapshot-left", "snapshot-right")

    # Fixed roots cannot move. An unrelated alternative must not be prepared.
    edges("anchor", V, snapshot=sources.url("snapshot-left"))
    edges("branch", V, snapshot=sources.url("snapshot-right"))
    edges("carrier", V, router=MID)
    edges("carrier", MID, spare=sources.url("spare"))
    p.select("fixed-conflict", anchor=V, branch=V, carrier=RANGE, router=RANGE)
    sources.attach(p)
    p.cmd("sync", fail="conflict:snapshot")
    sources.expect("snapshot-left")
    required_origins(p)
    retry_cursor_growth(p, sources)
    retry_locked_index(p, sources)
    retry_pinned_chain(p, sources)
    retry_missing_archive(p, sources)


def required_origins(parent):
    p = Project(parent.base / "required-origins", parent.qq, parent.qqc)
    high = "1.2.0"
    for version in (V, MID, high):
        package(p.registry, "proxy", version)
    package(p.registry, "relay", V, proxy=MID)
    package(p.registry, "relay", MID, proxy=high)
    package(p.registry, "router", V, relay=MID)
    package(p.registry, "router", MID)
    package(p.registry, "a_addon")
    package(p.registry, "z_peer")
    package(p.registry, "z_peer", MID)
    package(p.registry, "z_peer", high)
    package(p.registry, "driver", bridge=V)
    package(p.registry, "bridge")
    bridge = p.registry / f"pkgs/bridge-{V}/qq.toml"

    sources = ArchiveSources(p.base)
    sources.write("first", "snapshot")
    sources.alias("second", "first")
    first = p.registry / f"pkgs/a_addon-{V}/qq.toml"
    last = p.registry / f"pkgs/z_peer-{MID}/qq.toml"
    first.write_text(manifest("a_addon", V, {}, urls={"snapshot": sources.url("first")}))
    roots = dict(a_addon=V, driver=V, z_peer=RANGE, relay=RANGE, router=RANGE)

    # An independent release change must not hide two required origins.
    # Two names for the same archive still require distinct lock sources.
    # An older round can predate the bridge that sets the peer minimum.
    # A higher release alone cannot justify dropping that requirement.
    for kind, req in (("exact", MID), ("range", "^" + MID)):
        bridge.write_text(manifest("bridge", V, dict(z_peer=req)))
        for label in ("second", "first"):
            last.write_text(manifest("z_peer", MID, {}, urls={"snapshot": sources.url(label)}))
            for reverse in (False, True):
                ordered = dict(reversed(roots.items())) if reverse else roots
                p.select(f"origins-{kind}-{label}-{reverse}", **ordered)
                sources.attach(p)
                if label == "second":
                    p.cmd("sync", fail="conflict:snapshot")
                else:
                    p.sync(a_addon=V, driver=V, bridge=V, z_peer=MID, snapshot=V, relay=MID, router=V, proxy=high)
                    p.cmd("pkg-verify")
                sources.expect("first")


def _replay_registry(p, sources, name, watcher, width, missing=()):
    versions = [f"1.0.{i}" for i in range(width)]
    sources.write("replay-prior", "replay")
    sources.write("replay-final", "replay", **{name: versions[-1]})

    def offer(parent, version, label):
        row = p.registry / "pkgs" / f"{parent}-{version}" / "qq.toml"
        row.write_text(manifest(parent, version, {}, urls={"replay": sources.url(label)}))

    for version in versions:
        package(p.registry, name, version)
        if version != versions[-1]:
            offer(name, version, "replay-unavailable" if version in missing else "replay-prior")
    package(p.registry, watcher)
    offer(watcher, V, "replay-final")
    return versions[-1]


def retry_cursor_growth(p, sources):
    # Every rejected release prepares one more manifest. That cannot restart
    # the search from the first release or spend the full round budget.
    last = _replay_registry(p, sources, "ladder", "watcher", 40)
    p.select("cursor-growth", ladder=RANGE, watcher=V)
    sources.attach(p)
    p.sync_checked(ladder=last, watcher=V, replay=V)
    p.cmd("pkg-verify")


def retry_locked_index(p, sources):
    last = _replay_registry(p, sources, "outer", "zobserver", 2)
    p.select("unread-pin", outer=V)
    sources.attach(p)
    p.sync(outer=V, replay=V)
    # Keep the cached parent pin while allowing its two sources to dispute
    # the unpinned child.
    _drop_pin(p, "replay", 2)
    p.select("unread-pin", outer=V, zobserver=V)
    sources.attach(p)
    p.cmd("sync", fail="conflict:replay")

    p.select("unread-pin", outer=RANGE, zobserver=V)
    sources.attach(p)
    p.sync_checked(outer=last, zobserver=V, replay=V)
    p.cmd("pkg-verify")
    rows = {row["name"]: row for row in tomllib.loads(p.lock.read_text())["pkg"]}
    if rows["replay"]["source"] != "url:" + sources.url("replay-final"):
        raise AssertionError(rows["replay"])


def retry_missing_archive(p, sources):
    # A speculative middle release fails before the next source conflict can
    # be reported. The saved retry must still reach the final release.
    last = _replay_registry(p, sources, "steps", "witness", 3, missing=("1.0.1",))
    p.select("missing-archive", steps=RANGE, witness=V)
    sources.attach(p)
    p.sync_checked(steps=last, witness=V, replay=V)
    p.cmd("pkg-verify")
    sources.expect("replay-prior", "replay-final")


def _drop_pin(p, name, count):
    header, *tables = p.lock.read_text().split("[[pkg]]")
    kept = [row for row in tables if f'name = "{name}"' not in row]
    if len(tables) != count or len(kept) != count - 1:
        raise AssertionError(tables)
    p.lock.write_text(header + "".join("[[pkg]]" + row for row in kept))


def retry_pinned_chain(p, sources):
    # Only the last pin in the first chain can retire the disputed archive.
    # Indexes opened during replay add candidates without replaying earlier pins.
    width, next_version = 40, "1.0.1"
    early = [f"ancestor{i:02}" for i in range(width)]
    late = [f"observer{i:02}" for i in range(width)]
    sources.write("chain-prior", "snapshot")
    sources.write("chain-final", "snapshot", **{early[-1]: next_version})

    def chain(names, versions, req, archive):
        for name, child in zip(names, names[1:]):
            for version in versions:
                package(p.registry, name, version, **{child: req})
        for version in versions:
            package(p.registry, names[-1], version)
        row = p.registry / "pkgs" / f"{names[-1]}-{V}" / "qq.toml"
        row.write_text(manifest(names[-1], V, {}, urls={"snapshot": sources.url(archive)}))

    chain(early, (V, next_version), RANGE, "chain-prior")
    chain(late, (V,), V, "chain-final")
    p.select("pinned-chain", **{early[0]: V})
    sources.attach(p)
    p.sync(**dict.fromkeys([*early, "snapshot"], V))
    _drop_pin(p, "snapshot", width + 1)
    p.select("pinned-chain", **{early[0]: RANGE, late[0]: V})
    sources.attach(p)
    expected = dict.fromkeys([*early, *late, "snapshot"], V)
    expected[early[-1]] = next_version
    p.sync_checked(**expected)
    p.cmd("pkg-verify")
    rows = {row["name"]: row for row in tomllib.loads(p.lock.read_text())["pkg"]}
    if rows["snapshot"]["source"] != "url:" + sources.url("chain-final"):
        raise AssertionError(rows["snapshot"])
