"""Cases where a temporary parent or cycle hides a valid minimum assignment."""
import os
import tomllib

from pkg_mvs_components import (
    HIGH, MID, independent_prepared_choices, populate, private_archive_leaves, settled_component_order,
)
from pkg_mvs_fixture import ArchiveSources, V, manifest, package

def prepared_choices(p):
    # Moving one parent alone cannot retire both the peer cycle and its incompatible target.
    graph = {
        "left": ({"peer": MID}, {}),
        "peer": ({"left": MID, "target": MID}, {}),
        "proxy": ({}, {"left": MID}, {}),
        "relay": ({"proxy": MID}, {"proxy": HIGH}),
        "router": ({"relay": MID}, {}),
        "target": ({}, {}),
    }
    want = {"left": V, "peer": MID, "proxy": HIGH, "relay": MID, "router": V, "target": V}

    def verify(client):
        p.select(client, **(dict.fromkeys(want, "^1.0.0") | {"target": V}))
        p.sync_checked(**want)
        p.stable_tidy(fresh=True)

    populate(p, graph)
    verify("initial")
    independent_prepared_choices(p, graph, want)
    if os.name == "posix":
        private_archive_leaves(p, graph, want)
    settled_component_order(p, graph, want)

    # A retired proxy must not force an index read for the compatible cached pin.
    populate(p, {"zeta": ({}, {})})
    for name in ("pinned", "upgrade"):
        p.select(name, zeta=V)
        p.sync(zeta=V)
    index = p.registry / "index/zeta.toml"
    saved = index.rename(p.base / "offline-index")
    proxy = p.registry / f"pkgs/proxy-{V}/qq.toml"
    proxy.write_text(manifest("proxy", V, {"zeta": MID}))
    p.select("pinned", zeta="^1.0.0", **(dict.fromkeys(want, "^1.0.0") | {"target": V}))
    p.sync_checked(zeta=V, **want)
    proxy.write_text(manifest("proxy", V, {}))

    # The surviving parent, on the other hand, requires the index to replace that pin.
    left = p.registry / f"pkgs/left-{V}/qq.toml"
    left.write_text(manifest("left", V, {"peer": MID, "zeta": MID}))
    p.select("upgrade", zeta="^1.0.0", **(dict.fromkeys(want, "^1.0.0") | {"target": V}))
    p.cmd("sync", fail="no_range:target")
    saved.rename(index)
    p.sync_checked(zeta=MID, **want)
    left.write_text(manifest("left", V, {"peer": MID}))

    # A single parent would suggest bridge 1.1.0. Both require the already prepared 1.2.0.
    populate(p, {"alpha": ({"bridge": ">=1.1.0"}, {}), "bridge": ({}, {}, {}),
                 "client": ({"bridge": ">=1.2.0"}, {}), "stale": ({"stale": V}, {})})
    want.update(alpha=V, bridge=HIGH, client=V, stale=MID)
    parent = p.registry / f"pkgs/router-{V}/qq.toml"
    parent.write_text(manifest("router", V, {"relay": MID, "stale": MID}))
    unused = p.registry / f"pkgs/bridge-{MID}"
    marker = "value() int: 215877\n"
    selected = "value() int: 215878\n"
    (unused / "lib.qq").write_text(marker)
    (p.registry / f"pkgs/bridge-{HIGH}/lib.qq").write_text(selected)
    verify("available")
    cached = {src.read_text() for src in p.cache.rglob("lib.qq")}
    if selected not in cached or marker in cached:
        raise AssertionError("unexpected set of cached bridge releases")
    unused.rename(p.base / "unavailable")
    verify("missing")


def joined_components(p):
    # A new release can join two groups. Unrelated trees must not crowd out that choice.
    populate(p, {"anchor": ({"branch": MID, "forward": ">=1.1.0"}, {}),
                 "branch": ({"anchor": MID, "forward": ">=1.2.0"}, {}),
                 "chain": ({}, {"anchor": MID}, {}), "driver": ({"chain": MID}, {"chain": HIGH}),
                 "entrypoint": ({"driver": MID, "ring": MID}, {}), "ring": ({"ring": V}, {}),
                 "pivot": ({"yard": MID}, {}), "yard": ({}, {}), "forward": ({}, {}, {})})
    trees = dict.fromkeys((f"z{i:02d}" for i in range(64)), V)
    for name in trees:
        package(p.registry, name, common=V)
    releases = {"anchor": V, "branch": MID, "chain": HIGH, "driver": MID, "entrypoint": V,
                "ring": MID, "pivot": MID, "yard": V, "forward": MID}
    roots = dict.fromkeys(releases | trees, "^1.0.0") | {"yard": V}
    p.select("disjoint", **roots)
    p.cmd("sync", fail="no_range:ring")
    bridge = p.registry / f"pkgs/forward-{MID}/qq.toml"
    bridge.write_text(manifest("forward", MID, {"pivot": MID}))
    p.select("joined", **roots)
    p.sync(common=V, **releases, **trees)


def fixed_source_components(p):
    # Relay's selected branch raises anchor and retires anchor's original branch bound.
    populate(p, {"anchor": ({"branch": V}, {}), "branch": ({}, {"anchor": MID}),
                 "relay": ({}, {"branch": MID}), "zaddon": ({},)})
    roots = {"anchor": "^1.0.0", "relay": MID}
    expected = {"anchor": MID, "branch": MID, "relay": MID}
    p.select("pure", **roots)
    p.sync_checked(**expected)
    if os.name != "posix":
        return

    # This registry package adds an unrelated, already resolved URL dependency.
    sources = ArchiveSources(p.base)

    def write_snapshot(**deps):
        sources.write("snapshot", "snapshot", **deps)
        sources.alias("alternate", "snapshot")

    write_snapshot()
    url, alternate = sources.url("snapshot"), sources.url("alternate")
    addon = p.registry / f"pkgs/zaddon-{V}/qq.toml"
    fixed_dep = f'[deps]\nsnapshot={{url="{url}"}}\n'
    addon.write_text(manifest("zaddon", V, {}) + fixed_dep)
    tools, fetches = sources.tools, sources.fetches

    for client, bound in (("with-addon", roots["anchor"]), ("unsatisfiable", V)):
        p.select(client, anchor=bound, relay=MID, zaddon=V)
        p.config["PATH"] = str(tools)
        if bound == V:
            p.cmd("sync", fail="no_range:branch")
        else:
            p.sync_checked(**expected, zaddon=V, snapshot=V)
            p.stable_tidy(fresh=True)

    # Driver replaces zaddon after its original snapshot has been prepared.
    write_snapshot(anchor=V)
    package(p.registry, "zaddon", MID)
    package(p.registry, "driver", zaddon=MID)
    roots.update(driver=V, zaddon="^1.0.0")
    expected.update(driver=V, zaddon=MID)
    p.select("retired-snapshot", **roots)
    p.config["PATH"] = str(tools)
    fetches.unlink(missing_ok=True)
    p.sync_checked(**expected)
    if not fetches.is_file() or fetches.read_text().splitlines() != [url]:
        raise AssertionError("expected one fetch for the retired snapshot")
    p.stable_tidy(fresh=True)

    # The same snapshot stays binding if another parent still reaches it.
    package(p.registry, "zsteady")
    steady = p.registry / f"pkgs/zsteady-{V}/qq.toml"
    steady.write_text(manifest("zsteady", V, {}) + fixed_dep)
    for client, bound in (("reachable-conflict", V), ("reachable-snapshot", "^1.0.0")):
        write_snapshot(anchor=bound)
        p.select(client, **roots, zsteady=V)
        p.config["PATH"] = str(tools)
        if bound == V:
            p.cmd("sync", fail="no_range:branch")
        else:
            p.sync_checked(**expected, zsteady=V, snapshot=V)

    prepared_fixed_parents(p, sources, write_snapshot)
    rejected_fixed_order(p, tools, url, alternate, write_snapshot, fetches)
    deferred_fixed_order(p, tools, url, alternate, write_snapshot, fetches)


def prepared_fixed_parents(p, sources, write_snapshot):
    tools, url = sources.tools, sources.url("snapshot")
    anchor = p.registry / f"pkgs/anchor-{V}/qq.toml"
    relay = p.registry / f"pkgs/relay-{MID}/qq.toml"
    fixed = f'snapshot = {{ url = "{url}" }}\n'
    relay.write_text(manifest("relay", MID, {}) + "[deps]\n" + fixed)
    write_snapshot(branch=MID)

    # One old edge brings relay into the disputed component. In both cases
    # its fixed child supplies the only reachable requirement for branch.
    for client, old in (("settled-parent", {}), ("participating-parent", {"relay": MID})):
        anchor.write_text(manifest("anchor", V, {"branch": V, **old}))
        p.select(client, anchor="^1.0.0", relay=MID)
        p.config["PATH"] = str(tools)
        p.sync_checked(anchor=MID, branch=MID, relay=MID, snapshot=V)
        rows = {row["name"]: row for row in tomllib.loads(p.lock.read_text())["pkg"]}
        if (rows["relay"]["deps"], rows["snapshot"]["deps"], rows["snapshot"]["source"]) != (
            ["snapshot"], ["branch"], "url:" + url
        ):
            raise AssertionError(rows)
        p.stable_tidy(fresh=True)

    # The original anchor release connects the fixed relay to the disputed names.
    leaves = dict.fromkeys((f"leaf{i:02d}" for i in range(62)), V)
    for name in leaves:
        package(p.registry, name)
    relay.write_text(manifest("relay", MID, leaves) + fixed)
    locks = []
    for i, roots in enumerate((dict(anchor="^1.0.0", relay=MID), dict(relay=MID, anchor="^1.0.0"))):
        p.select(f"wide-relay-{i}", **roots)
        sources.attach(p)
        p.sync_checked(anchor=MID, branch=MID, relay=MID, snapshot=V, **leaves)
        p.cmd("pkg-verify")
        sources.expect("snapshot")
        locks.append(p.lock.read_bytes())
    if locks[0] != locks[1]:
        raise AssertionError("root order changed the lock")
    p.select("wide-exact-anchor", anchor=V, relay=MID)
    sources.attach(p)
    p.cmd("sync", fail="no_range:branch")

    # The same closure has no influence once the release that owns it retires.
    relay.write_text(manifest("relay", MID, {"branch": MID}))
    anchor.write_text(manifest("anchor", V, {"branch": V}))

    # A prepared tree crosses the 64-name search limit through one fixed bound.
    leaves.pop("leaf61")
    package(p.registry, "zdriver", **leaves)
    driver = p.registry / f"pkgs/zdriver-{V}/qq.toml"
    driver.write_text(driver.read_text() + fixed)
    for client, bound in (("wide-compatible", {"anchor": "^1.0.0"}), ("wide-required", {"branch": MID})):
        if "branch" in bound:
            relay.write_text(manifest("relay", MID, {}))
            anchor.write_text(manifest("anchor", V, {"branch": V, "relay": MID}))
        write_snapshot(**bound)
        p.select(client, anchor="^1.0.0", relay=MID, zdriver="^1.0.0")
        p.config["PATH"] = str(tools)
        p.sync_checked(anchor=MID, branch=MID, relay=MID, snapshot=V, zdriver=V, **leaves)
        p.cmd("pkg-verify")

    relay.write_text(manifest("relay", MID, {"branch": MID}))
    anchor.write_text(manifest("anchor", V, {"branch": V}) + fixed)
    write_snapshot(branch=V)
    p.select("retired-participating-parent", anchor="^1.0.0", relay=MID)
    p.config["PATH"] = str(tools)
    p.sync_checked(anchor=MID, branch=MID, relay=MID)


def rejected_fixed_order(p, tools, url, alternate, write_snapshot, fetches):
    write_snapshot()
    # Different URLs serve identical bytes. Only matching origins can share a name.
    populate(p, {
        "first": ({"second": MID, "target": f"{V} || {HIGH}"}, {"target": MID}),
        "second": ({"first": MID, "target": f"{MID} || {HIGH}"}, {"target": V}),
        "target": ({}, {}, {"first": MID, "second": MID}),
    })
    first = p.registry / f"pkgs/first-{V}/qq.toml"
    second = p.registry / f"pkgs/second-{MID}/qq.toml"
    first_doc, second_doc = first.read_text(), second.read_text()
    first_edge = f'snapshot = {{ url = "{url}" }}\n'
    second_edge = f'snapshot = {{ url = "{alternate}" }}\n'
    roots = dict.fromkeys(("first", "second", "target"), "^1.0.0")

    def select(client, **bounds):
        p.select(client, **(roots | bounds))
        p.config["PATH"] = str(tools)
        fetches.unlink(missing_ok=True)

    def replay(want, requests):
        p.sync_checked(**want)
        p.cmd("pkg-verify")
        observed = fetches.read_text().splitlines()
        if observed != requests:
            raise AssertionError((requests, observed))

    first.write_text(first_doc + first_edge)
    second.write_text(second_doc + second_edge)
    select("invalid-fixed-order", first=V, second=MID)
    p.cmd("sync", fail="conflict:snapshot")
    select("alternate-fixed-order")
    replay(dict(first=MID, second=V, target=MID), [url, alternate])

    second.write_text(second_doc + first_edge)
    select("shared-fixed-order")
    p.sync_checked(first=V, second=MID, target=V, snapshot=V)
    p.cmd("pkg-verify")

    first.write_text(first_doc)
    second.write_text(second_doc + second_edge)
    select("direct-fixed-order")
    p.doc.write_text(p.doc.read_text() + first_edge)
    replay(dict(first=MID, second=V, target=MID, snapshot=V), [url])

    # The only viable order must keep the fixed child of the omitted prefix.
    leaves = dict.fromkeys((f"leaf{i:02d}" for i in range(61)), V)
    package(p.registry, "zsettled", target="^1.0.0", **leaves)
    settled = p.registry / f"pkgs/zsettled-{V}/qq.toml"
    settled.write_text(settled.read_text() + first_edge)
    select("wide-alternate-fixed-order", zsettled=V)
    p.sync_checked(first=MID, second=V, target=MID, zsettled=V, snapshot=V, **leaves)
    p.cmd("pkg-verify")
    rows = {row["name"]: row for row in tomllib.loads(p.lock.read_text())["pkg"]}
    if rows["snapshot"]["source"] != "url:" + url or rows["zsettled"]["deps"] != sorted(
        [*leaves, "snapshot", "target"]
    ):
        raise AssertionError((rows["snapshot"], rows["zsettled"]))


def deferred_fixed_order(p, tools, url, alternate, write_snapshot, fetches):
    # Both origins lead back to carrier. Once the registry choices stop moving,
    # the source conflict is the only reason to search for a different order.
    write_snapshot(carrier=MID)
    populate(p, {
        "base": ({"bridge": MID}, {}),
        "bridge": ({"base": MID}, {}),
        "carrier": ({}, {"bridge": MID}),
    })
    for name, version, origin in (("base", V, url), ("bridge", MID, alternate)):
        path = p.registry / f"pkgs/{name}-{version}/qq.toml"
        text = path.read_text()
        if "[deps]\n" not in text:
            text += "[deps]\n"
        path.write_text(text + f'snapshot = {{ url = "{origin}" }}\n')
    roots = dict.fromkeys(("base", "bridge", "carrier"), "^1.0.0")

    p.select("unavoidable-source-conflict", **(roots | dict(base=V, bridge=MID)))
    p.config["PATH"] = str(tools)
    fetches.unlink(missing_ok=True)
    p.cmd("sync", fail="conflict:snapshot")
    if not fetches.is_file() or fetches.read_text().splitlines() != [url]:
        raise AssertionError("expected one archive request for the exact conflicting order")

    def replay(client, **extra):
        p.select(client, **roots, **extra)
        p.config["PATH"] = str(tools)
        fetches.unlink(missing_ok=True)
        p.sync_checked(base=MID, bridge=V, carrier=V, **dict.fromkeys(extra, V))
        p.cmd("pkg-verify")
        if not fetches.is_file() or fetches.read_text().splitlines() != [url, alternate]:
            raise AssertionError("expected both origins to be prepared by ordinary resolution")

    replay("deferred-source-conflict")
    # These leaves sort before the disputed choices. Their subsets must
    # not spend the search budget before the source conflict is retried.
    leaves = dict.fromkeys((f"aleaf{i:02d}" for i in range(32)), "^1.0.0")
    populate(p, dict.fromkeys(leaves, ({}, {})))
    package(p.registry, "aowner0", carrier="^1.0.0", **leaves)
    package(p.registry, "aowner1", carrier="^1.0.0", **dict(list(leaves.items())[1::2]))
    replay("deferred-with-leaves", aowner0=V, aowner1=V, **leaves)
    # A ring gives each leaf a different pair of required parents.
    # Unconditional ranges must still leave room for the alternative origin.
    names = list(leaves)[:7]
    owners = {}
    for i, name in enumerate(names):
        owner = f"zparent{i}"
        package(p.registry, owner, carrier="^1.0.0", **{n: leaves[n] for n in (name, names[i - 1])})
        owners[owner] = V
    replay("deferred-with-ring", **owners, **{n: leaves[n] for n in names})
    replay("deferred-with-equivalent-bounds", **owners, **dict.fromkeys(names, ">=1.0.0 <2.0.0"))


def terminal_choices(p):
    # Picking this leaf first still excludes beta's first release, even
    # though its incoming bound would repeat the direct request.
    req = "^1.0.0"
    populate(p, {"aleaf": ({}, {}), "beta": ({"aleaf": req, "gamma": MID}, {}),
                 "gamma": ({"beta": MID}, {})})
    p.select("leaf-order", aleaf=req, beta=req, gamma=req)
    p.sync_checked(aleaf=V, beta=MID, gamma=V)

    # The first proxy release raises a and c before q retires it.
    # All releases are prepared. Orders that block k cannot finish
    # or expose a new release, even with eight raised children.
    leaves = dict.fromkeys("defghij", ({}, {}))
    graph = {
        "a": ({}, {"b": req, **dict.fromkeys(("c", *leaves), MID)}),
        "b": ({},), "c": ({}, {"a": MID}), **leaves,
        "k": ({"a": req},), "p": ({"a": MID, "c": MID}, {}), "q": ({"p": MID},),
    }
    populate(p, graph)
    p.select("retired-cycle", **dict.fromkeys(graph, req))
    p.sync_checked(**(dict.fromkeys(graph, V) | {"p": MID}))
    p.cmd("pkg-verify")

    # A temporary chain upgrades left, closing a cycle through peer. The final chain needs neither upgrade.
    populate(p, {
        "left": ({"peer": MID}, {"peer": V}),
        "peer": ({"left": MID}, {}),
        "proxy": ({}, {"left": MID}, {}),
        "relay": ({"proxy": MID}, {"proxy": HIGH}),
        "router": ({"relay": MID}, {}),
    })
    want = {"left": V, "peer": MID, "proxy": HIGH, "relay": MID, "router": V}
    roots = dict.fromkeys(want, "^1.0.0")
    p.select("cycle", **roots)
    p.sync_checked(**want)
    p.select("forced", **(roots | {"left": MID}))
    p.cmd("sync", fail="cycle")

    # The same parent can request an unavailable transitive release. Keep the error if that parent is required.
    left = p.registry / f"pkgs/left-{MID}/qq.toml"
    peer = p.registry / f"pkgs/peer-{V}/qq.toml"
    left.write_text(manifest("left", MID, {}))
    peer.write_text(manifest("peer", V, {"left": MID, "target": MID}))
    package(p.registry, "target")
    p.select("retired", **roots)
    p.sync_checked(**want)
    p.select("required", **(roots | {"peer": V}))
    p.cmd("sync", fail=f"no_ver:{MID}")

    # A missing checkout can mask the separate range retry that drops the unreachable parent.
    package(p.registry, "target", MID)
    (p.registry / f"pkgs/target-{MID}").rename(p.base / "unavailable")
    populate(p, {"ring": ({"ring": V}, {})})
    router = p.registry / f"pkgs/router-{V}/qq.toml"
    router.write_text(manifest("router", V, {"relay": MID, "ring": MID}))
    p.select("masked", ring="^1.0.0", **roots)
    p.sync_checked(ring=MID, **want)


def deferred_indexes(p):
    # The initial bounds select leaf 1.1.0 and leave carrier pointing to itself.
    # Letting bridge select leaf first exposes the minimum that raises carrier and removes the cycle.
    populate(p, {
        "bridge": ({"carrier": "latest", "leaf": "^1.0.0"}, {}),
        "carrier": ({"leaf": MID, "carrier": V}, {}),
        "leaf": ({"carrier": MID}, {}),
    })
    p.select("deferred", bridge="^1.0.0", carrier="^1.0.0")
    p.sync_checked(bridge=V, carrier=MID, leaf=V)

    # A repeating choice must let a waiting index through. That index can settle the choice.
    populate(p, {"origin": ({"origin": MID}, {})})
    trees = dict.fromkeys((f"side{i}" for i in range(6)), V)
    for name in trees:
        populate(p, {name: ({"common": V}, {"common": V})})
    roots = dict.fromkeys(trees, "^1.0.0")
    p.select("oscillating", origin="^1.0.0", **roots)
    p.cmd("sync", fail="resolve_mvs_cycle")
    shared = p.registry / f"pkgs/common-{V}/qq.toml"
    shared.write_text(manifest("common", V, {"origin": MID}))
    p.select("settled", origin="^1.0.0", **roots)
    p.sync_checked(origin=MID, common=V, **trees)


def deferred_pins(p):
    # An unavailable pin can only be replaced after the surviving peer brings in helper.
    populate(p, {"base": ({}, {}), "helper": ({}, {"base": MID}),
                 "left": ({"right": MID, "helper": MID}, {}), "right": ({"left": MID}, {})})
    bounds = "^1.0.0"
    roots = dict.fromkeys(("base", "left", "right"), bounds)
    cases = ("pending", "pinned", "indexed")
    for client in (*cases, "stalled"):
        pins = {"base": V}
        if client == "pinned":
            pins["helper"] = V
        p.select(client, **pins)
        p.sync(**pins)
        cached, = (f for f in p.cache.rglob("qq.toml") if tomllib.loads(f.read_text())["name"] == "base")
        cached.parent.rename(p.app / "saved-base")
    (p.registry / f"pkgs/base-{V}").rename(p.base / "missing-base")

    # First try an unread index, then an incompatible cached pin for the same helper.
    for client in cases:
        if client == "indexed":
            # Both peers constrain helper, so the index is known but the required release is not prepared.
            right = p.registry / f"pkgs/right-{V}/qq.toml"
            right.write_text(manifest("right", V, {"left": MID, "helper": V}))
            roots["helper"] = bounds
        p.select(client, **roots)
        p.sync_checked(base=MID, helper=MID, left=V, right=MID)
        p.cmd("pkg-verify")

    # Only after the peers enter recovery does bridge expose the unavailable base pin.
    populate(p, {"east": ({"west": MID, "bridge": V, "leaf": MID}, {}),
                 "west": ({"east": MID, "bridge": V}, {}),
                 "bridge": ({"leaf": bounds, "base": bounds},), "leaf": ({"base": MID}, {})})
    p.select("stalled", east=bounds, west=bounds)
    p.sync_checked(base=MID, bridge=V, east=MID, leaf=V, west=V)


def failed_edge_budget(p):
    # Two roots and three children leave 4091 slots for a failed release's sparse edges.
    populate(p, {"receiver": ({"receiver": V, "missing": V}, {}), "floor": ({"receiver": MID},)})
    for count in (4091, 4092):
        package(p.registry, "missing", V, deps=[f"leaf@1.0.{i}" for i in range(count)])
        (p.registry / f"pkgs/missing-{V}").rename(p.base / f"absent-{count}")
        p.select(str(count), receiver="^1.0.0", floor=V)
        if count == 4091:
            p.sync(receiver=MID, floor=V)
        else:
            p.cmd("sync", fail="resolve_limit_edges")
        (p.registry / "index/missing.toml").unlink()
