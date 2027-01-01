"""Resolve intersecting package ranges offline and replay the locks in both compilers."""
import argparse
import itertools
import os
import subprocess
import tempfile
from pathlib import Path

from pkg_mvs_components import check_fixture, scoped_source_replay
from pkg_mvs_fixture import ROOT, Project, V, manifest, package, run
from test_pkg_mvs_artifacts import check_provisional_artifacts
from test_pkg_mvs_peers import (
    deferred_indexes,
    deferred_pins,
    failed_edge_budget,
    fixed_source_components,
    joined_components,
    prepared_choices,
    terminal_choices,
)


__all__ = ["ROOT", "Project", "V", "manifest", "package", "run"]


def intersections(p):
    bounds = ("^1.0.0", ">=1.4.0 <2.0.0", ">=1.6.0 <1.9.0")
    for i, order in enumerate(itertools.permutations(bounds)):
        # Vary the bounds attached to each name even if discovery sorts the roots.
        deps = {f"node{i}{j}": V for j in range(3)}
        for name, req in zip(deps, order, strict=True):
            package(p.registry, name, deps=["common@" + req])
        p.select(f"app{i}", **deps)
        p.sync(**deps, common="1.8.0")
    p.check()


def retired(p):
    # The first bridge release has both a stronger bound and an extra child.
    package(p.registry, "unused")
    package(p.registry, "bridge", deps=["common@>=1.8.0", "unused@1.0.0"])
    package(p.registry, "bridge", "1.1.0", ["common@^1.0.0"])
    package(p.registry, "anchor", deps=["bridge@>=1.1.0"])
    for i, (req, limit) in enumerate(itertools.product(("1.1.0", "^1.0.0"), ("^1.0.0", "<1.5.0"))):
        p.select(f"app{i}", anchor=V, bridge=req, common=limit)
        p.sync(anchor=V, bridge="1.1.0", common=V)
    p.check()
    # A compatible lock must survive an intermediate requirement that excludes it.
    p.select("pinned", common="1.5.0")
    p.sync(common="1.5.0")
    package(p.registry, "root", deps=["anchor@1.0.0"])
    index = p.registry / "index/common.toml"
    index.rename(index.with_suffix(".offline"))
    p.select("pinned", root=V, bridge="^1.0.0", common="^1.0.0")
    p.sync(root=V, anchor=V, bridge="1.1.0", common="1.5.0")


def provisional(p):
    check_provisional_artifacts(p, package)


def retired_source(p):
    # Two successive bounds select child 1.1 temporarily. Only that release
    # requests common from the registry. The live graph needs its local copy.
    package(p.registry, "anchor", deps=["child@>=1.1.0"])
    package(p.registry, "root", deps=["later@1.0.0"])
    package(p.registry, "later", deps=["child@>=1.2.0"])
    package(p.registry, "child")
    package(p.registry, "child", "1.1.0")
    package(p.registry, "child", "1.2.0")
    (p.registry / "index/common.toml").unlink()
    child = p.registry / "pkgs/child-1.1.0/qq.toml"
    empty = p.base / "no-tools"
    empty.mkdir()
    # On the second pass the local parent's edge arrives before or after child's.
    for owner, edge in itertools.product(("aowner", "zowner"), ("registry", "url")):
        owner += edge
        req = f'"{V}"' if edge == "registry" else '{url="https://example.invalid/common.tgz"}'
        child.write_text(manifest("child", "1.1.0", {}) + f"[deps]\ncommon={req}\n")
        local = p.base / owner
        local.mkdir()
        (local / "qq.toml").write_text(
            f'name="{owner}"\nversion="{V}"\n[deps]\ncommon={{path="../registry/pkgs/common-{V}"}}\n'
        )
        (local / "lib.qq").write_text("value() int: 1\n")

        def select(client, owner=owner, **deps):
            p.select(owner + client, **deps, **{owner: V})
            p.config["PATH"] = str(empty)
            doc = p.doc.read_text().replace(f'{owner} = "{V}"', f'{owner} = {{path="../{owner}"}}')
            p.doc.write_text(doc)

        select("pinned")
        p.sync(common=V, **{owner: V})
        for client in ("fresh", "pinned"):
            select(client, anchor=V, child="^1.0.0", root=V)
            p.sync_checked(anchor=V, child="1.2.0", common=V, root=V, later=V, **{owner: V})
        select("conflict", anchor=V, child="^1.0.0")
        p.cmd("sync", fail="conflict:common")
        select("pinned", anchor=V, child="1.1.0")
        p.cmd("sync", "--locked", fail="drift:child")
        p.cmd("sync", fail="drift:common")


def sparse(p):
    package(p.registry, "alpha", deps=["common@^1.0.0"])
    package(p.registry, "beta", deps=["common@>=1.5.0 <1.9.0"])
    cases = (({"common": ">=1.5.0 <1.9.0"}, "lock_mvs_conflict:common"), ({"beta": V}, "not_locked:beta"))
    for i, (added, reason) in enumerate(cases):
        warm = f"warm{i}"
        p.select(warm, alpha=V)
        p.sync(alpha=V, common=V)
        p.select(warm, alpha=V, **added)
        p.cmd("sync", "--locked", fail=reason)
        if "common" in added:
            p.check("drift")
        want = dict(added, common="1.5.0")
        p.sync_checked(alpha=V, **want)
        p.select(f"fresh{i}", alpha=V, **added)
        p.sync_checked(alpha=V, **want)

    # Either peer can raise the other. The sparse array order must not choose which one.
    for name, peer in (("left", "right"), ("right", "left")):
        package(p.registry, name, deps=[f"{peer}@1.1.0"])
        package(p.registry, name, "1.1.0")
    package(p.registry, "hub", deps=["left@^1.0.0", "right@^1.0.0"])
    p.select("forward", hub=V)
    p.sync(hub=V, left=V, right="1.1.0")
    first = p.lock.read_bytes()
    index = p.registry / "index/hub.toml"
    prefix = index.read_text().split("deps =", 1)[0]
    index.write_text(prefix + 'deps = ["right@^1.0.0", "left@^1.0.0"]\n')
    p.select("reverse", hub=V)
    p.query("tidy")
    if p.lock.read_bytes() != first:
        raise AssertionError("sparse dependency order changed the lock")

    # The direct edge already occupies one of the 4096 traversal slots.
    package(p.registry, "wide", deps=["common@^1.0.0"] * 4096)
    p.select("duplicate-edges", wide=V)
    p.cmd("sync", fail="resolve_limit_edges")


def workspace_order(p):
    p.select(units=V)
    for name in ("left", "right", "units"):
        (p.app / name).mkdir()
    (p.app / "units/qq.toml").write_text(manifest("units", V, {}))
    (p.app / "units/lib.qq").write_text("value() int: 1\n")
    (p.app / "left/qq.toml").write_text('[deps]\nunits={path="../units"}\n')
    # Beyond the small-sort cutoff, equal names can change places in the partition.
    deps = {f"dep{i}": V for i in range(19)}
    for name in deps:
        package(p.registry, name)
    (p.app / "right/qq.toml").write_text(manifest("right", V, deps))
    locks = []
    for members in ('"left","right"', '"right","left"'):
        p.doc.write_text('[deps]\nunits={path="./units"}\n' + f'[workspace]\nmembers=[{members}]\n')
        p.lock.unlink(missing_ok=True)
        p.query("tidy")
        locks.append(p.lock.read_bytes())
        p.expect_lock(**deps, units=V)
        p.check()
    if locks[0] != locks[1]:
        raise AssertionError("workspace member order changed the lock")


def ceiling(p):
    # An old pin must also move down when a new transitive upper bound excludes it.
    for i, sparse_only in enumerate((False, True)):
        alpha, beta = f"alpha{i}", f"beta{i}"
        for name, req in ((alpha, "^1.0.0"), (beta, "<1.8.0")):
            if sparse_only:
                package(p.registry, name, deps=["common@" + req])
            else:
                package(p.registry, name, common=req)
        p.select(f"warm{i}", **{alpha: V}, common="1.8.0")
        p.sync(**{alpha: V}, common="1.8.0")
        deps = {alpha: V, beta: V}
        for client in (f"warm{i}", f"fresh{i}"):
            p.select(client, **deps, common="^1.0.0")
            p.sync_checked(**deps, common=V)


def mixed(p):
    # The index and manifest can constrain the same child independently.
    for i, (index, doc) in enumerate(itertools.permutations(("<1.5.0", "^1.0.0"))):
        name = f"alpha{i}"
        package(p.registry, name, deps=["common@" + index], common=doc)
        p.select(f"warm{i}", **{name: V})
        p.sync(**{name: V}, common=V)
        for client in (f"warm{i}", f"fresh{i}"):
            p.select(client, **{name: V}, common=">=1.5.0 <2.0.0")
            p.cmd("sync", fail="no_range:common")


def latest(p):
    package(p.registry, "common", "2.0.0-rc.1")
    pairs = (("common", "common@<1.8.0"), ("common@latest", "common@^1.0.0"))
    orders = itertools.chain.from_iterable(itertools.permutations(deps) for deps in pairs)
    for i, (left, right) in enumerate(orders):
        parent, a, b = f"parent{i}", f"left{i}", f"right{i}"
        package(p.registry, a, deps=[left])
        package(p.registry, b, deps=[right])
        package(p.registry, parent, deps=[a + "@" + V, b + "@" + V])
        p.select(parent, **{parent: V})
        p.sync(**{parent: V, a: V, b: V}, common=V)
        direct = f"direct{i}"
        package(p.registry, direct, deps=[left, right])
        p.select(direct, **{direct: V})
        p.sync(**{direct: V}, common=V)
    p.select("highest", common="latest")
    p.sync_checked(common="1.9.0")
    package(p.registry, "alpha", deps=["common", "common@latest"])
    for client, direct in (("implicit", {}), ("both", {"common": " latest "})):
        p.select(client, alpha=V, **direct)
        p.sync_checked(alpha=V, common="1.9.0")


def pins(p):
    package(p.registry, "alpha", deps=["common"])
    p.select(alpha=V, common="1.5.0")
    p.sync(alpha=V, common="1.5.0")
    for req in ("<1.8.0", "^1.0.0", "latest"):
        p.select(alpha=V, common=req)
        p.sync_checked(alpha=V, common="1.5.0")


def registry_aliases(p):
    # A local alias can coincide with a real package that already has a pin.
    package(p.registry, "units")
    p.select(common=V)
    p.sync(common=V)
    before = p.snapshot()
    for args in (("add", "units@" + V, "--as", "common"), ("get", "units", "--as", "missing"),
                 ("add", "common=units@^1.0.0", "--dry-run")):
        row = p.query(*args, ok=False)
        if row != {"ok": False, "err": "registry_alias_unsupported:units"} or p.snapshot() != before:
            raise AssertionError((args, row))
    p.query("add", "units@" + V, "--as", "units")
    p.expect_lock(common=V, units=V)


def add(p):
    names = ("alpha", "beta", "gamma")
    targets = ("alpha", "gamma")
    specs, initial = dict.fromkeys(names, "latest"), dict.fromkeys(names, V)
    for name in names:
        package(p.registry, name)
    for target in targets:
        p.select(target, **specs)
        p.sync(**initial)
    # Updating the first or last pin must preserve every unrelated release.
    for name in names:
        package(p.registry, name, "1.1.0")
    for target in targets:
        p.select(target, **specs)
        p.cmd("add", "--dev", "beta@latest")
        p.cmd("add", target + "@1.1.0")
        p.expect_lock(**{**initial, target: "1.1.0"})
        p.check()


def versions(p):
    build, other = "1.9.1+build.1", "1.9.1+build.2"
    for version in ("1.0.0-rc.10", "1.0.0-rc.2", "0.3.0", "0.2.4", "0.0.4", "0.0.4-rc.3", build):
        package(p.registry, "common", version)
    cases = (("^0.0.4-rc.2 <0.0.4", "0.0.4-rc.3"), ("^0.0.4-rc.4", "0.0.4"), ("^0.2.0", "0.2.4"),
             ("1.5.x", "1.5.0"), ("~1.8.0", "1.8.0"), (">=1.8.0 || 1.5.0", "1.5.0"),
             (">=1.0.0-rc.1 <1.0.0", "1.0.0-rc.2"), ("=" + other, build), (">=" + other, build))
    for i, (req, want) in enumerate(cases):
        p.select(f"app{i}", common=req)
        p.sync_checked(common=want)
    for req, err in (("^1.2", "bad_spec:common"), ("1.3.0", "no_ver:1.3.0"), (other, "no_ver:" + other)):
        p.select(common=req)
        p.cmd("sync", fail=err)
    package(p.registry, "vcommon", "v1.0.0")
    p.select(vcommon="1.0.0")
    p.sync_checked(vcommon="v1.0.0")
    p.select(common=build)
    p.sync_checked(common=build)
    p.select(common=other)
    p.cmd("sync", "--locked", fail="drift:common")
    p.check("drift")


def locked(p):
    package(p.registry, "alpha", deps=["common@>=1.5.0"])
    p.select(alpha=V)
    p.sync(alpha=V, common="1.5.0")
    offline = p.base / "offline"
    p.registry.rename(offline)
    p.cmd("sync", "--locked")
    p.check()
    offline.rename(p.registry)
    p.cache.rename(p.base / "saved-cache")
    p.cmd("sync", "--locked", fail="cache_missing")
    if any(p.cache.rglob("lib.qq")):
        raise AssertionError("locked sync restored an unavailable cache entry")


def metadata(p):
    p.registry = p.registry.rename(p.base / "metadata registry")
    # A pinned release must satisfy both the source fragment and every saved edge.
    package(p.registry, "alpha", deps=["common@<2.0.0", "common@>=1.5.0", "common@<2.0.0"])
    p.select(alpha=V)
    p.sync(alpha=V, common="1.5.0")
    original = p.lock.read_text()
    edge = 'index_deps = ["common@<2.0.0", "common@>=1.5.0"]\n'
    source = p.quoted_registry_source("common", "1.5.0")
    if edge not in original or source not in original:
        raise AssertionError(original)
    for text, err in (
        (original.replace('version = "1.5.0"', 'version = "1.8.0"'), "lock_version_mismatch:common"),
        (original.replace("common@>=1.5.0", "common@>=1.8.0"), "lock_mvs_conflict:common"),
        (original.replace("common@>=1.5.0", "missing@>=1.5.0"), "lock_bad_index_deps"),
        (original.replace(source, '"registry:#common@1.5.0"'), "lock_version_mismatch:common"),
    ):
        p.lock.write_text(text)
        p.cmd("sync", "--locked", fail=err)
        p.check(err)
    # A known empty index does not grant a name-only edge. Legacy locks do.
    p.lock.write_text(original.replace(edge, "index_deps = []\n"))
    p.check("lock_deps_mismatch:alpha")
    p.lock.write_text(original.replace(edge, ""))
    p.cmd("sync", "--locked")
    p.check()
    p.lock.write_text(original.replace(edge, "").replace(source, '"path:common"'))
    p.check("drift:common")


def mounted(p):
    # Merge a real, cached release that only the mounted parent's manifest excludes.
    p.select(common="1.8.0")
    p.sync(common="1.8.0")
    other = p.lock.read_text().split("[[pkg]]", 1)[1]
    conflict = "lock_mvs_conflict:common"
    for name, extra in (("alpha", []), ("beta", ["common@^1.0.0"])):
        package(p.registry, name, deps=extra, common="<1.8.0")
        p.lock.unlink()
        p.select(**{name: V})
        p.sync_checked(**{name: V}, common=V)
        prefix = p.lock.read_text().rsplit("[[pkg]]", 1)[0]
        p.lock.write_text(prefix + "[[pkg]]" + other)
        p.cmd("sync", "--locked", fail=conflict)
        p.check(conflict)

    # An active path uses its live manifest, even with a custom source directory.
    p.select("local", alpha=V)
    local = p.registry / "pkgs" / f"alpha-{V}"
    (local / "code").mkdir()
    (local / "lib.qq").rename(local / "code/lib.qq")
    doc = local / "qq.toml"
    doc.write_text(manifest("alpha", V, {"common": "<1.8.0"}, 'src="code"\n'))
    p.doc.write_text(p.doc.read_text().replace(f'alpha = "{V}"', f'alpha = {{path="../registry/pkgs/alpha-{V}"}}'))
    p.sync_checked(alpha=V, common=V)
    doc.write_text(doc.read_text().replace("<1.8.0", ">1.8.0"))
    p.check(conflict)
    p.doc.write_text(p.doc.read_text().split("[deps]")[0])
    p.check()


def origins(p):
    package(p.registry, "alpha")
    p.select(alpha=V)
    root = p.registry / "pkgs"
    local = root / f"alpha-{V}"
    doc = local / "qq.toml"
    head = doc.read_text()
    edge = '[deps]\ncommon = {path="../common-1.0.0"}\n'
    doc.write_text(head + edge)
    p.doc.write_text(p.doc.read_text().replace(f'alpha = "{V}"', f'alpha = {{path="../registry/pkgs/alpha-{V}"}}'))
    p.sync_checked(alpha=V, common=V)
    original = p.lock.read_text()
    source = f"path:../registry/pkgs/common-{V}"
    for replacement in ("path:../registry/pkgs/common-1.8.0", f"registry:{p.registry.as_uri()}#common@{V}"):
        p.lock.write_text(original.replace(source, replacement))
        p.check("drift:common")
    # Exact Git revisions and commits in a merged lock must agree before any fetch.
    rev = "1" * 40
    url = "https://example.invalid/common.git"
    pin = original.replace(source + '"', f'git:{url}#{rev}"\ncommit = "{rev}"')
    doc.write_text(head + f'[deps]\ncommon = {{git="{url}", rev="{rev}"}}\n')
    p.lock.write_text(pin)
    p.check()
    p.lock.write_text(pin.replace(f'commit = "{rev}"', f'commit = "{"2" * 40}"'))
    p.check("lock_commit_mismatch:common")
    p.lock.write_text(original)
    doc.write_text(head)
    p.check("lock_deps_mismatch:alpha")
    for extra, error in (('[allow-unsafe]\ncommon=[]\n"common"=["all"]\n', "dup_allow_unsafe:common"),
                         ("[notes]\nvalue=1\nvalue=2\n", "bad_manifest")):
        doc.write_text(head + edge + extra)
        p.check(error)
    doc.write_text(head + edge.replace("../common", ".././common"))
    p.check()
    # A lock-only path can be checked with both local checkouts offline.
    p.doc.write_text(p.doc.read_text().split("[deps]")[0])
    root.rename(p.registry / "offline")
    p.check()


def active_paths(p):
    p.select()
    header = p.doc.read_text()
    root = p.registry / "pkgs"
    main = p.app / "src/main.qq"
    for name in ("alpha", "bridge", "unused", "zeta"):
        package(p.registry, name)
    for name, child in (("alpha", "bridge"), ("zeta", "bridge"), ("bridge", "common")):
        parent = root / f"{name}-{V}"
        (parent / "qq.toml").write_text(manifest(name, V, {}) + f'[deps]\n{child}={{path="../{child}-{V}"}}\n')
        (parent / "lib.qq").write_text(f"import {child}\nvalue() int: {child}.value()\n")
    p.doc.write_text(header + "[deps]\n" + "".join(
        f'{name}={{path="../registry/pkgs/{name}-{V}"}}\n' for name in ("alpha", "unused", "zeta")))
    main.write_text("import alpha\nmain() int: alpha.value()\n")
    leaf = root / f"common-{V}/lib.qq"
    app = p.doc.read_text()
    leaf.write_text("value() int: 6\n")
    p.sync(alpha=V, bridge=V, common=V, unused=V, zeta=V)
    # Refresh shared descendants and their aliases together.
    leaf.write_text("value() int: 7\n")
    p.cmd("sync", "--locked", fail="drift:common")
    p.doc.write_text(app + f'frozen={{path="../registry/pkgs/common-{V}"}}\n')
    p.cmd("tidy")
    p.cmd("sync", "--locked")
    p.doc.write_text(app)
    (root / f"unused-{V}").rename(p.base / "offline")

    def expect(code):
        before = p.snapshot()
        runs = [subprocess.run([tool, "run", "-t", "interp", "src/main.qq"], cwd=p.app, env=p.config,
                               capture_output=True, timeout=30, check=False) for tool in (p.qq, p.qqc)]
        if any(r.returncode != code or r.stdout or r.stderr for r in runs):
            raise AssertionError((code, runs))
        if p.snapshot() != before:
            raise AssertionError("running with a live dependency rewrote the manifest or lock")

    expect(7)
    stamp = leaf.stat()
    leaf.write_text("value() int: 8\n")
    os.utime(leaf, ns=(stamp.st_atime_ns, stamp.st_mtime_ns))
    expect(8)

    # A lock-only alias of the edited directory must still use its cached contents.
    for x, y in (("alpha", "frozen"), ("frozen", "alpha")):
        main.write_text(f"import {x}\nimport {y}\nmain() int: alpha.value()*10+frozen.value()\n")
        expect(87)

    # Importing the leaf alone must still validate the path from the project.
    main.write_text("import common\nmain() int: common.value()\n")
    p.check()
    (root / f"alpha-{V}/qq.toml").write_text(manifest("alpha", V, {}))
    p.check("lock_deps_mismatch:alpha")

    # The importing parent already proved its edge. Do not require a
    # second, unused parent of the same child to be present or current.
    main.write_text("import zeta\nmain() int: zeta.value()\n")
    expect(8)
    (root / f"alpha-{V}").rename(p.base / "unavailable")
    expect(8)

    # With no active root, the same lock resolves to the original cached tree.
    p.doc.write_text(header)
    root.rename(p.registry / "offline")
    expect(7)


def conflicts(p):
    package(p.registry, "alpha", deps=["common@<1.5.0"])
    package(p.registry, "beta", deps=["common@>=1.8.0"])
    p.select(alpha=V, beta=V)
    p.cmd("sync", fail="no_range:common")
    package(p.registry, "first", deps=["second@1.0.0"])
    package(p.registry, "second", deps=["first@1.0.0"])
    p.select(first=V)
    p.cmd("sync", fail="cycle")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = parser.parse_args()
    check_fixture(args.qq, "fixed", 4)
    print("settled_prefix PASS")
    suites = (intersections, retired, provisional, retired_source, sparse, workspace_order, ceiling, mixed, latest,
              pins, add, registry_aliases, versions, locked, metadata, mounted, origins, active_paths,
              prepared_choices, joined_components, fixed_source_components, terminal_choices,
              deferred_indexes, deferred_pins,
              failed_edge_budget, conflicts, scoped_source_replay)
    for case in suites:
        with tempfile.TemporaryDirectory(prefix="qq-mvs-") as d:
            case(Project(Path(d).resolve(), args.qq.resolve(), args.qqc.resolve()))
        print(case.__name__, "PASS")


if __name__ == "__main__":
    main()
