"""Registry component fixtures for package resolution."""
import tomllib

from pkg_mvs_fixture import ArchiveSources, Project, V, manifest, package
from seed_fixture import seed_copy

MID, HIGH = "1.1.0", "1.2.0"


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
        locked = {row["name"]: row for row in tomllib.loads(p.lock.read_text())["pkg"]}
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
    locked = {row["name"]: row for row in tomllib.loads(p.lock.read_text())["pkg"]}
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
