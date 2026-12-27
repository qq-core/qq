"""Exercise provisional registry artifacts, repeated choices, and index parsing."""

import json
import os
import subprocess
import tomllib

from seed_fixture import seed_copy


def _missing_artifact(project, directory):
    before = project.snapshot()
    result = subprocess.run([project.qq, "sync", "--json"], cwd=project.app,
                            env=project.config, text=True, capture_output=True, timeout=30)
    assert result.returncode == 1 and not result.stderr, result
    error = json.loads(result.stdout)["err"]
    assert error.startswith("missing:") and error.replace("\\", "/").endswith(f"/{directory}"), error
    assert before == project.snapshot(), "failed sync changed the manifest or lock"


def _repeat_exact(project, tool, name, sha=None):
    before = project.snapshot()
    result = subprocess.run([tool, "add", f"{name}@1.0.0", "--dry-run", "--json"], cwd=project.app,
                            env=project.config, text=True, capture_output=True, timeout=30)
    assert result.returncode == int(sha is None) and not result.stderr, result
    row = json.loads(result.stdout)
    if sha is None:
        assert row["err"].startswith("missing:") and row["err"].replace("\\", "/").endswith(f"/index/{name}.toml"), row
    else:
        assert row["dry"] and row["pkgs"][0]["sha256"] == sha, row
    assert project.snapshot() == before


def _check_file_registry_uri(project, package):
    name = "local registry #+ 50%20" if os.name == "nt" else "local registry #+ 50%20 é"
    project.registry = project.registry.rename(project.base / name)
    raw = f"file://{project.registry.as_posix()}"
    encoded = project.registry.as_uri()
    forward = seed_copy(project.base / "registry-forward", project.qqc, forward_to=project.qq)
    routes = (("file-uri", encoded, project.qq), ("file-raw", raw, forward))
    locks = []
    for client, setting, tool in routes:
        project.select(client, common="1.0.0")
        project.config["QQ_REGISTRY"] = setting
        project.cmd("sync", tool=tool)
        project.expect_lock(common="1.0.0")
        locks.append(project.lock.read_bytes())
    assert locks[0] == locks[1], "equivalent registry spellings produced different pins"
    common_sha = tomllib.loads(locks[0].decode())["pkg"][0]["sha256"]

    original, legacy = project.registry, project.base / "registry%20literal"
    project.registry = project.registry.rename(legacy)
    package(project.registry, "obsolete")
    legacy_origin = f"file://{legacy.as_posix()}"
    project.select("file-legacy", obsolete="1.0.0")
    project.config["QQ_REGISTRY"] = legacy_origin
    project.sync(obsolete="1.0.0")
    legacy_lock = project.lock.read_text(encoding="utf-8")
    assert f"{legacy_origin}#obsolete@" in legacy_lock
    legacy_sha = tomllib.loads(legacy_lock)["pkg"][0]["sha256"]

    canonical = project.base / "registry literal"
    project.registry = project.registry.rename(canonical)
    legacy.mkdir()
    project.select("file-canonical", common="^1.0.0")
    assert project.config["QQ_REGISTRY"] == legacy_origin
    project.sync(common="1.0.0")
    canonical_lock = project.lock.read_bytes()
    assert f"file://{canonical.as_posix()}#common@".encode() in canonical_lock
    legacy.rmdir()
    canonical.rename(project.base / "offline-registry")
    project.registry = original
    for client, setting, tool in routes:
        project.select(client, common="1.0.0")
        project.config["QQ_REGISTRY"] = raw if setting == encoded else encoded
        project.cmd("sync", "--locked", tool=tool)
        project.check()
        _repeat_exact(project, tool, "common", common_sha)
    project.registry = legacy
    project.select("file-legacy", obsolete="1.0.0")
    for setting in legacy_origin, legacy.as_uri():
        project.config["QQ_REGISTRY"] = setting
        for _, _, tool in routes:
            project.cmd("sync", "--locked", tool=tool)
            _repeat_exact(project, tool, "obsolete", legacy_sha)

    project.registry = canonical
    project.select("file-canonical", common="^1.0.0")
    project.config["QQ_REGISTRY"] = (project.base / "another registry").as_uri()
    project.cmd("sync", "--locked", fail="drift:common")
    project.config["QQ_REGISTRY"] = canonical.as_uri()
    # Simulate an obsolete origin with spelling equal to the configured URI.
    obsolete = legacy_lock.split("[[pkg]]", 1)[1].replace(legacy_origin, canonical.as_uri(), 1)
    project.lock.write_bytes(canonical_lock + ("\n[[pkg]]" + obsolete).encode())
    project.cmd("sync", "--locked", fail="lock_extra_packages")
    project.sync(common="1.0.0")
    assert project.lock.read_bytes() == canonical_lock

    # A different active pin establishes the canonical origin for exact add.
    project.select("file-canonical", common="1.0.0", obsolete="1.0.0")
    project.lock.write_bytes(canonical_lock + ("\n[[pkg]]" + obsolete).encode())
    _repeat_exact(project, forward, "obsolete")


def _workspace_choices(project, package):
    old, new = "1.0.0", "1.1.0"
    reg = project.registry
    for version in (old, new):
        package(reg, "boundary", version)

    for mirror in (False, True):
        alpha, beta = f"alpha{int(mirror)}", f"beta{int(mirror)}"
        for name, peer in ((alpha, beta), (beta, alpha)):
            # Each initial release raises its peer. Only one mixed graph is
            # valid, and mirroring the boundary reverses the required branch.
            blocked = (name == alpha) == mirror
            bounds = {"boundary": new} if blocked else {}
            package(reg, name, old, [f"{peer}@{new}"], **bounds)
            package(reg, name, new)
        project.select(f"workspace-{int(mirror)}", boundary=old)
        with project.doc.open("a") as doc:
            doc.write('[workspace]\nmembers = ["app", "suite"]\n')
        for member, table, dep in (("app", "deps", alpha), ("suite", "dev-deps", beta)):
            root = project.app / member
            root.mkdir()
            (root / "qq.toml").write_text(f'name = "{member}"\n[{table}]\n{dep} = "^1.0.0"\n')
        project.sync(**{alpha: new if mirror else old, beta: old if mirror else new, "boundary": old})
        lock = project.lock.read_bytes()
        project.cmd("tidy")
        assert project.lock.read_bytes() == lock, "tidy changed the fresh minimum"
        project.cmd("sync", "--locked")

    # Each ordinary restart here proposes only one change. A temporarily
    # incompatible release has to be considered before the chain can settle.
    for name, lower, higher in (
        ("a", {}, {"c": new}),
        ("b", {"a": new}, {"d": new, "c": old}),
        ("c", {"a": old}, {"d": new}),
        ("d", {"b": new, "c": old}, {}),
    ):
        package(reg, name, old, **lower)
        package(reg, name, new, **higher)
    project.select("staggered-workspace", a="^1.0.0", b="^1.0.0")
    with project.doc.open("a") as doc:
        doc.write('[workspace]\nmembers = ["suite"]\n')
    suite = project.app / "suite"
    suite.mkdir()
    (suite / "qq.toml").write_text('name = "suite"\n[dev-deps]\nc = "^1.0.0"\nd = "^1.0.0"\n')
    project.sync(a=new, b=old, c=new, d=new)

    # These four assignments lead back to one another with no valid lock.
    for version, peer in ((old, new), (new, old)):
        package(reg, "turn", version, [f"phase@{peer}"])
        package(reg, "phase", version, [f"turn@{version}"])
    project.select("repeating-choices", turn="^1.0.0", phase="^1.0.0")
    project.cmd("sync", fail="resolve_mvs_cycle")


def _receiver_range_choices(project, package):
    old, minimum, high = "1.0.0", "1.1.0", "1.2.0"
    reg = project.registry
    for mirror in range(2):
        receiver = f"receiver{mirror}"
        reporter = "areporter1" if mirror else "zreporter0"
        ends = (f"aedge{mirror}", f"zedge{mirror}")
        blocker, floor = ends if mirror else ends[::-1]
        package(reg, receiver, high)
        package(reg, receiver, old, **{blocker: old})
        package(reg, receiver, minimum)
        package(reg, blocker, deps=[f"{receiver}@{old}"])
        package(reg, floor, **{receiver: f">={minimum} <2.0.0"})
        package(reg, reporter, **{floor: old})

        roots = {receiver: "^1.0.0", reporter: old}
        final = {reporter: old, floor: old}
        exact = f"receiver-exact-{mirror}"
        project.select(exact, **{**roots, receiver: high})
        project.sync_checked(**final, **{receiver: high})
        project.select(exact, **roots)
        project.sync_checked(**final, **{receiver: high})

        project.select(f"receiver-cold-{mirror}", **roots)
        project.sync_checked(**final, **{receiver: minimum})
        lock = project.lock.read_bytes()
        project.cmd("tidy")
        assert project.lock.read_bytes() == lock

        guard = f"guard{mirror}"
        package(reg, guard, **{receiver: old})
        project.select(f"receiver-independent-{mirror}", **roots, **{guard: old})
        project.cmd("sync", fail=f"no_range:{receiver}")
        project.select(exact, **roots, **{guard: old})
        project.cmd("sync", fail=f"no_range:{receiver}")
        project.select(f"receiver-exact-conflict-{mirror}", **{**roots, receiver: old})
        project.cmd("sync", fail=f"no_range:{receiver}")

    # The preferred trial may still reach the blocker or fail to prepare.
    for retry in ("reopens", "unavailable"):
        receiver, reporter, floor, blocker = (
            f"{retry}_{name}" for name in ("receiver", "reporter", "floor", "blocker")
        )
        package(reg, receiver, old, **{blocker: old})
        edge = {blocker: old} if retry == "reopens" else {"missing_trial_child": old}
        package(reg, receiver, minimum, **edge)
        package(reg, blocker, **{receiver: old})
        package(reg, floor, **{receiver: minimum})
        package(reg, reporter, **{floor: old})
        project.select(retry, **{receiver: "^1.0.0", reporter: old})
        project.cmd("sync", fail=f"no_range:{receiver}")


def _terminal_range_order(project, package):
    old, new, high, broad = "1.0.0", "1.1.0", "1.2.0", "^1.0.0"
    reg = project.registry
    for i, held_prefix in enumerate(("aheld", "zheld")):
        held, receiver, reporter, floor, blocker = (
            f"{name}_held{i}" for name in (held_prefix, "receiver", "reporter", "floor", "blocker")
        )
        package(reg, held, old)
        package(reg, held, new)
        package(reg, receiver, old, **{blocker: old})
        package(reg, receiver, new)
        package(reg, blocker, **{held: old, receiver: old})
        package(reg, floor, **{receiver: f">={new} <2.0.0"})
        package(reg, reporter, **{floor: old})
        # Changing the held package cannot retire the conflicting edge.
        project.select(f"held-order-{i}", **{held: new, receiver: broad, reporter: old})
        project.sync_checked(**{held: new, receiver: new, reporter: old, floor: old})

    for i, (a_prefix, b_prefix) in enumerate((("alpha", "zbeta"), ("zalpha", "beta"))):
        a, b, a_block, b_block, floor, reporter = (
            f"{name}_trial{i}" for name in (a_prefix, b_prefix, "ablock", "bblock", "floor", "reporter")
        )
        package(reg, a, old, **{a_block: old})
        package(reg, a, new)
        unavailable = reg / "pkgs" / f"{a}-{new}"
        unavailable.rename(project.base / f"trial-unavailable-{i}")
        package(reg, a, high)
        package(reg, b, old, **{b_block: old})
        package(reg, b, new, **{a: f">={high} <2.0.0"})
        package(reg, a_block, **{a: old})
        package(reg, b_block, **{b: old})
        package(reg, floor, **{a: f">={new} <2.0.0", b: f">={new} <2.0.0"})
        package(reg, reporter, **{floor: old})

        # Advancing b first introduces the bound that skips the unavailable a release.
        project.select(f"trial-order-{i}", **{a: broad, b: broad, reporter: old})
        project.sync_checked(**{a: high, b: new, reporter: old, floor: old})
        lock = project.lock.read_bytes()
        project.cmd("tidy")
        assert project.lock.read_bytes() == lock


def check_provisional_artifacts(project, package):
    old, new = "1.0.0", "1.1.0"
    registry = project.registry
    package(registry, "parent", deps=[f"child@>={new}"])
    package(registry, "child", old, deps=["missing@1.0.0"])
    package(registry, "child", new)
    (registry / f"pkgs/parent-{old}/lib.qq").write_text("import child\nvalue() int: child.value()\n")

    # Neither an unused child index nor a missing retired artifact blocks sync.
    project.select("orphan", parent=old, child="^1.0.0")
    project.sync(parent=old, child=new)
    (registry / f"pkgs/child-{old}").rename(project.base / "unavailable")
    project.select("orphan-dev", parent=old)
    with project.doc.open("a") as doc:
        doc.write('[dev-deps]\nchild = "^1.0.0"\n')
    project.sync(parent=old, child=new)
    project.check()

    # A missing artifact for the final minimum stays an error.
    project.select("required-artifact", child="^1.0.0")
    _missing_artifact(project, f"child-{old}")

    # An unavailable child of a retired release must disappear on the next pass.
    package(registry, "root", deps=[f"later@{old}"])
    package(registry, "later", deps=[f"switch@>={new}"])
    package(registry, "switch", old, deps=[f"stranded@{old}"])
    package(registry, "switch", new)
    package(registry, "stranded", old)
    (registry / f"pkgs/stranded-{old}").rename(project.base / "stranded-unavailable")
    project.select("retired-branch", root=old, switch="^1.0.0")
    project.sync(root=old, later=old, switch=new)

    # A cold pin cannot recover from a malformed index by keeping a parsed prefix.
    package(registry, "needs_new", deps=[f"source@>={new}"])
    package(registry, "source", old)
    package(registry, "source", new)
    project.select("cold-index", source=old)
    project.sync(source=old)
    project.cache.rename(project.base / "warm-cache")
    with (registry / "index/source.toml").open("a") as index:
        index.write(f'[[version]]\nnum="{new}"\nsource="dir:pkgs/source-{new}"\n')
    project.select("cold-index", needs_new=old, source="^1.0.0")
    before = project.snapshot()
    project.cmd("sync", fail=f"idx_dup_ver:{new}")
    assert before == project.snapshot(), "failed sync changed the manifest or lock"

    # Sparse index edges can retire a release even when its checkout is unavailable.
    package(registry, "blocker", old, [f"target@<{new}"])
    package(registry, "blocker", new)
    package(registry, "driver", old)
    package(registry, "driver", new)
    package(registry, "sparse_parent", old, [f"target@>={new}"])
    package(registry, "target", new, [f"blocker@>={new}", f"driver@>={new}"])
    project.select("sparse-legacy", driver=old)
    project.sync(driver=old)
    assert "index_deps" not in project.lock.read_text()
    project.cache.rename(project.base / "driver-legacy-cache")
    package(registry, "driver_edge", old)
    index = registry / "index/driver.toml"
    index_text = index.read_text()
    index.write_text(index_text.replace("deps = []", f'deps = ["driver_edge@{old}"]', 1))
    project.select("sparse-known", driver=old)
    project.sync(driver=old, driver_edge=old)
    assert "index_deps" in project.lock.read_text()
    project.cache.rename(project.base / "driver-known-cache")
    (registry / f"pkgs/driver-{old}").rename(project.base / "driver-unavailable")
    hints = [f"blocker@>={new}"] + ["driver@^1.0.0"] * 4095
    index.write_text(index_text.replace("deps = []", f"deps = {json.dumps(hints)}", 1))
    deps = dict(blocker="^1.0.0", driver="^1.0.0", sparse_parent=old)
    for app in ("sparse-legacy", "sparse-known"):
        project.select(app, **deps)
        _missing_artifact(project, f"driver-{old}")
    project.select("sparse-retired", **deps)
    project.sync(blocker=new, driver=new, sparse_parent=old, target=new)

    _workspace_choices(project, package)
    _receiver_range_choices(project, package)
    _terminal_range_order(project, package)
    _check_file_registry_uri(project, package)
