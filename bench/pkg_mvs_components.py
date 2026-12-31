"""Registry components and source replay for package resolution."""
from collections import Counter
import os
import sys
import tomllib

from pkg_mvs_fixture import ArchiveSources, Project, ROOT, V, manifest, package
from seed_fixture import seed_copy
from test_stdlib_inline import check

sys.path.insert(0, str(ROOT / "tools"))
from direct_discovery import declared_tests

MID, HIGH, RANGE = "1.1.0", "1.2.0", "^1.0.0"


def populate(p, rows):
    for name, releases in rows.items():
        for i, deps in enumerate(releases):
            package(p.registry, name, (V, MID, HIGH)[i], **deps)


def _independent_groups(graph, want, count=12):
    rows, expected, roots = {}, {}, {}
    for i in range(count):
        names = {name: f"group{i:02d}_{name}" for name in graph}
        for name, releases in graph.items():
            rows[names[name]] = tuple({names[d]: req for d, req in deps.items()} for deps in releases)
            expected[names[name]] = want[name]
            roots[names[name]] = V if name == "target" else "^1.0.0"
    return rows, expected, roots


def independent_prepared_choices(p, graph, want):
    # The independent prepared rows overflow the bit set when grouped together.
    rows, expected, roots = _independent_groups(graph, want)
    # Untouched leaf pins make one group wider until the compatible prefix is reduced.
    leaves = dict.fromkeys((f"wide_leaf_{i:02d}" for i in range(64)), V)
    first, second = rows["group00_router"]
    rows["group00_router"] = (first | leaves, second)
    roots.update(leaves)
    expected.update(leaves)
    populate(p, rows | dict.fromkeys(leaves, ({},)))
    basekit = p.base / "basekit"
    basekit.mkdir()
    (basekit / "qq.toml").write_text(manifest("basekit", V, {}))
    (basekit / "lib.qq").write_text("value() int: 1\n")

    forward = seed_copy(p.base / "component-forward", p.qqc, forward_to=p.qq)
    lock = None
    for client, requirements, tool in (("independent", roots, p.qq),
                                       ("reversed", dict(reversed(roots.items())), forward)):
        p.select(client, **requirements)
        with p.doc.open("a") as doc:
            doc.write('basekit = { path = "../basekit" }\n')
        p.cmd("sync", tool=tool)
        p.expect_lock(basekit=V, **expected)
        p.cmd("pkg-verify", tool=tool)
        if lock is not None and p.lock.read_bytes() != lock:
            raise AssertionError("manifest order changed the lock")
        lock = p.lock.read_bytes()

    # The exact floor retires the failed pin and its conflicting cross-component edge.
    package(p.registry, "aa_base", deps=[f"group00_target@{MID}"], group00_target=MID)
    package(p.registry, "aa_base", MID)
    package(p.registry, "aa_floor", aa_base=MID)
    retired_clients = (("retired", roots, p.qq), ("retired-reversed", dict(reversed(roots.items())), forward))
    for client, _, _ in retired_clients:
        p.select(client, aa_base=V)
        p.sync(aa_base=V, group00_target=MID)
        p.cache.rename(p.app / "old-cache")
    (p.registry / f"pkgs/aa_base-{V}").rename(p.base / "missing-aa-base")
    for client, requirements, tool in retired_clients:
        p.select(client, **requirements, aa_base="^1.0.0", aa_floor=V)
        p.cmd("sync", tool=tool)
        p.expect_lock(**expected, aa_base=MID, aa_floor=V)
        p.cmd("pkg-verify", tool=tool)

    # An exact root that still needs the missing release must fail without a lock.
    p.select("required-missing", **roots, aa_base=V)
    before = p.snapshot()
    row = p.query("sync", ok=False)
    if "aa_base" not in row["err"] or p.snapshot() != before:
        raise AssertionError((row, "expected the required release failure and no lock"))

    p.select("impossible", **(roots | {"group11_peer": V}))
    before = p.snapshot()
    row = p.query("sync", ok=False)
    if not row["err"].startswith("no_range:") or p.snapshot() != before:
        raise AssertionError((row, "expected unchanged manifest and absent lock"))


def private_archive_leaves(parent, graph, want):
    p = Project(parent.base / "archive-component", parent.qq, parent.qqc)
    rows, expected, roots = _independent_groups(graph, want, 3)
    populate(p, rows | {"sibling": ({}, {})})
    sources = ArchiveSources(p.base)
    sources.write("archive", "snapshot")
    sources.write("second", "backup")
    url, second = sources.url("archive"), sources.url("second")
    expected_edges = {name: sorted(rows[name][(V, MID, HIGH).index(version)])
                      for name, version in expected.items()}
    expected_edges.update(snapshot=[], backup=[], sibling=[])
    roots.update(sibling="^1.0.0")
    expected.update(snapshot=V, backup=V, sibling=MID)
    forward = seed_copy(p.base / "archive-forward", p.qqc, forward_to=p.qq)
    cases = (("shared", p.qq, {"aa_shared": {"snapshot": url, "backup": second}}),
             ("split", forward, {"zz_first": {"snapshot": url}, "zz_second": {"backup": second}}))
    for client, tool, owners in cases:
        edges = expected_edges.copy()
        for i, (addon, urls) in enumerate(owners.items()):
            sibling = {"sibling": MID} if i == 0 else {}
            package(p.registry, addon)
            doc = p.registry / f"pkgs/{addon}-{V}/qq.toml"
            doc.write_text(manifest(addon, V, sibling, urls=urls))
            edges[addon] = sorted(sibling.keys() | urls.keys())
        owner_versions = dict.fromkeys(owners, V)
        requirements = roots | owner_versions
        if client == "split":
            # Only the minimum of two compatible releases requires the backup.
            package(p.registry, "zz_second", MID)
            requirements["zz_second"] = "^1.0.0"
            requirements = dict(reversed(requirements.items()))
        p.select(client, **requirements)
        sources.attach(p)
        p.cmd("sync", tool=tool)
        p.expect_lock(**(expected | owner_versions))
        p.cmd("pkg-verify", tool=tool)
        sources.expect("archive", "second")
        locked = p.lock_rows()
        for name, deps in edges.items():
            if locked[name].get("deps", []) != deps:
                raise AssertionError((name, deps, locked[name]))
        for name, source in (("snapshot", url), ("backup", second)):
            if locked[name]["source"] != "url:" + source:
                raise AssertionError(locked[name])

    # A later floor retires both the archive source and the bound on sibling.
    sources.alias("moved", "archive")
    moved = sources.url("moved")
    package(p.registry, "zz_first", MID)
    doc = p.registry / f"pkgs/zz_first-{MID}/qq.toml"
    doc.write_text(manifest("zz_first", MID, {}, urls={"snapshot": moved}))
    package(p.registry, "zz_floor", zz_first=MID)
    p.select("replaced", **roots, zz_first="^1.0.0", zz_floor=V)
    sources.attach(p)
    selected = expected | {"sibling": V, "zz_first": MID, "zz_floor": V}
    del selected["backup"]
    p.sync(**selected)
    p.cmd("pkg-verify")
    sources.expect("archive", "moved")
    locked = p.lock_rows()
    if locked["snapshot"]["source"] != "url:" + moved or locked["zz_first"]["deps"] != ["snapshot"]:
        raise AssertionError((locked["snapshot"], locked["zz_first"]))

    # The same root release is forced by a range, including when only the pin is available.
    package(p.registry, "aa_shared", "2.0.0")
    expected["aa_shared"] = V
    requests = {"aa_shared": "^1.0.0"}
    p.select("unique", **roots, **requests)
    sources.attach(p)
    p.sync(**expected)
    sources.expect("archive", "second")
    lock = p.lock.read_bytes()
    # A live path and a registry parent contribute the same permanent bounds.
    package(p.registry, "relay", **requests)
    local = p.base / "local"
    local.mkdir()
    (local / "qq.toml").write_text(manifest("local", V, {"relay": "^1.0.0"}))
    (local / "lib.qq").write_text("value() int: 1\n")
    # A disputed lock pin in a separate group cannot change this route.
    p.select("cached-proxy", group00_proxy=HIGH)
    p.sync(group00_proxy=HIGH)
    for client in ("transitive", "cached-proxy"):
        p.select(client, **roots)
        with p.doc.open("a") as doc:
            doc.write('local = { path = "../local" }\n')
        sources.attach(p)
        p.sync(local=V, relay=V, **expected)
        p.cmd("pkg-verify")
        sources.expect("archive", "second")
        route = p.query("why", "snapshot")["path"]
        if route != ["local", "relay", "aa_shared", "snapshot"]:
            raise AssertionError(route)

    p.select("pinned", **requests)
    sources.attach(p)
    p.sync(aa_shared=V, sibling=MID, snapshot=V, backup=V)
    (p.registry / "index/aa_shared.toml").rename(p.base / "offline-index")
    p.select("pinned", **roots, **requests)
    p.sync(**expected)
    sources.expect("archive", "second")
    if p.lock.read_bytes() != lock:
        raise AssertionError("the cached archive owner changed the selected releases")


def settled_component_order(parent, graph, want):
    for count, variants in ((1, (("a", 3, False), ("z", 3, False))),
                            (12, (("a", 9, False), ("z", 9, False), ("a_wide", 14, True)))):
        p = Project(parent.base / f"settled-components-{count}", parent.qq, parent.qqc)
        _settled_cases(p, graph, want, count, variants)


def _settled_cases(p, graph, want, count, variants):
    rows, expected, roots = _independent_groups(graph, want, count)
    broad = "^1.0.0"
    release_versions = (V, MID, HIGH)
    extra_roots = {}
    for prefix, width, _ in variants:
        leaves = {f"{prefix}_leaf{i:02d}": broad for i in range(width)}
        parents = {f"{prefix}_parent{i}": (leaves, leaves) for i in range(2)}
        rows.update(dict.fromkeys(leaves, ({}, {})) | parents)
        extra_roots[prefix] = leaves | dict.fromkeys(parents, broad)
    # These names are already settled while the peer groups still need search.
    populate(p, rows)
    forward = seed_copy(p.base / "component-forward", p.qqc, forward_to=p.qq)
    for prefix, _, latest in variants:
        extra = extra_roots[prefix]
        if latest:
            extra[f"{prefix}_leaf00"] = "latest"
        requirements = roots | extra
        versions = expected | dict.fromkeys(extra, V)
        lock = None
        for reversed_manifest, tool in ((False, p.qq), (True, forward)):
            ordered = dict(reversed(requirements.items())) if reversed_manifest else requirements
            client = f"settled-{prefix}-{reversed_manifest}"
            p.select(client, **ordered)
            p.cmd("sync", tool=tool)
            p.expect_lock(**versions)
            p.cmd("pkg-verify", tool=tool)
            text = p.lock.read_text()
            if lock is not None and text != lock:
                raise AssertionError("manifest order changed the lock")
            lock = text
            for pkg in tomllib.loads(text)["pkg"]:
                wanted = rows[pkg["name"]][release_versions.index(pkg["version"])]
                if sorted(pkg.get("deps", [])) != sorted(wanted):
                    raise AssertionError((pkg, wanted))

            p.select(client, **(ordered | {f"group{count - 1:02d}_peer": V}))
            before = p.snapshot()
            row = p.query("sync", tool=tool, ok=False)
            if not row["err"].startswith("no_range:") or p.snapshot() != before:
                raise AssertionError((row, "expected the prior lock to be retained"))


def check_fixture(compiler, fixture, count):
    path = f"selfhost/src/pkg_mvs_{fixture}_test.qq"
    expected = Counter((path, name) for name in declared_tests(ROOT / path).elements())
    if len(expected) != count or expected.total() != count:
        raise ValueError(f"expected {count} distinct cases in {path}")
    check(compiler, "interp", False, (path,), expected, timeout=60, release=False)


def scoped_source_replay(p):
    check_fixture(p.qq, "peer_replay", 11)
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
        rows = {name: row["source"] for name, row in p.lock_rows().items()}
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
    for version in (V, MID, HIGH):
        package(p.registry, "proxy", version)
        package(p.registry, "z_peer", version)
    package(p.registry, "relay", V, proxy=MID)
    package(p.registry, "relay", MID, proxy=HIGH)
    package(p.registry, "router", V, relay=MID)
    package(p.registry, "router", MID)
    package(p.registry, "a_addon")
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
                    p.sync(a_addon=V, driver=V, bridge=V, z_peer=MID, snapshot=V, relay=MID, router=V, proxy=HIGH)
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
    rows = p.lock_rows()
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
    rows = p.lock_rows()
    if rows["snapshot"]["source"] != "url:" + sources.url("chain-final"):
        raise AssertionError(rows["snapshot"])
