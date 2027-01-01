"""Check locked vendor replay when local checkouts stay behind."""
import json
import os
import re
import shutil
import subprocess

from pkg_mvs_fixture import V, manifest, run
from seed_fixture import seed_copy

ORIGIN = "dep checkout"
ITEM = "struct Item: n int\nmake() Item: Item{17}\nread(v Item) int: v.n\n"
ORIGINAL = "value() int: 17\n"
EDIT = "value() int: 29\n"
LOCKED = (("sync", "--locked"), ("pkg-verify",), ("vendor",))


def package(p, tool, cwd, *args, expected=None, errors=()):
    result = run(tool, args, cwd, p.config)
    if result.returncode != int(bool(errors)) or result.stderr:
        raise AssertionError((tool, cwd, args, expected or errors, result))
    row = json.loads(result.stdout)
    if errors:
        diagnostics = [row.get("err", ""), *(item["err"] for item in row.get("bad", []))]
        if row.get("ok") is not False or not any(
            diag == error or (error.endswith(":") and diag.startswith(error))
            for diag in diagnostics for error in errors
        ):
            raise AssertionError((tool, cwd, args, errors, row))
    elif row != expected:
        raise AssertionError((tool, cwd, args, expected, row))


def run_program(p, tool, cwd, *args, status=0, errors=()):
    result = subprocess.run([tool, *args], cwd=cwd, env=p.config,
                            capture_output=True, text=True, timeout=60)
    expected_error = any(re.search(rf"(?<!\w){re.escape(error)}", result.stderr)
                         for error in errors)
    if (result.returncode != status or result.stdout or
            (errors and not expected_error) or (not errors and result.stderr)):
        raise AssertionError((tool, cwd, args, status, errors, result))


def snapshot(p):
    root = p.lock.parent
    vendor = root / "vendor"
    files = tuple((path.relative_to(vendor), (path.stat().st_mtime_ns, path.read_bytes())
                   if path.is_file() else None) for path in sorted(vendor.rglob("*")))
    workspace = None
    if root != p.app:
        workspace = ((root / "qq.toml").read_bytes(),
                     (p.app / "qq.lock").exists(), (p.app / "vendor").exists())
    return p.snapshot(), workspace, vendor.exists(), files


def unchanged(p, before):
    if snapshot(p) != before:
        raise AssertionError("replay changed the manifest, lock, or vendor tree")


def omit_vendor_detour(p, before):
    vendor = p.lock.parent / "vendor"
    detour = vendor / "units/detour"
    detour.rmdir()
    removed = detour.relative_to(vendor)
    after = (*before[:-1], tuple(row for row in before[-1] if row[0] != removed))
    unchanged(p, after)
    return after


def make_alias(checkouts):
    (checkouts / "routed/hop").mkdir(parents=True)
    (checkouts / "via").symlink_to("routed/hop", target_is_directory=True)


def retarget_alias(checkouts):
    alias = checkouts / "via"
    (checkouts / "other/routed/hop").mkdir(parents=True)
    alias.unlink()
    alias.symlink_to("other/routed/hop", target_is_directory=True)


def relocate(p, *, workspace, external_alias=False, reentry=False, nested=False, enclosed=None):
    p.select("original/workspace/apps/app" if workspace else "original/app")
    root = p.app.parents[1] if workspace else p.app
    relative = f"{'../../../' if workspace else '../'}{ORIGIN}/units"
    units = root.parent / ORIGIN / "units"
    units.mkdir(parents=True)
    (p.app / "src/main.qq").write_text(
        "import units\nimport twin\nmain() int: (units.value()+twin.value())/2\n" if enclosed else
        "import units\nmain() int: units.value()\n")
    declaration = manifest("app", V, {}, 'entry = "src/main.qq"\n')
    declaration += f'[deps]\nunits = {{ path = "{relative}" }}\n'
    expected = {"units": V}
    if workspace:
        (root / "qq.toml").write_text('[workspace]\nmembers = ["apps/app"]\n')
        (units / ("target" if enclosed else "detour")).mkdir()
        outer = root.parent if nested else units.parent
        outside = "../../" if nested else "../" if reentry else "./detour/../../"
        if external_alias:
            make_alias(outer)
            outside += "via/../../"
        if nested:
            route = outside + f"{ORIGIN}//./units/../../scale"
        else:
            route = outside + ("units/detour/../../scale" if reentry else "scale")
        package_dir, name = units, "units"
        if enclosed:
            # After ../ the dependency route passes through the parent's snapshot.
            package_dir, name = units / "sub", "steps"
            package_dir.mkdir()
            declaration += f'twin = {{ path = "{relative}" }}\n'
            expected.update(steps=V, twin=V)
            if enclosed == "direct":
                declaration += f'steps = {{ path = "{relative}/sub" }}\n'
                (units / "qq.toml").write_text(manifest("units", V, {}))
                (units / "lib.qq").write_text("zero() int: 0\n")
                (p.app / "src/main.qq").write_text(
                    "import units\nimport twin\nimport steps\nmain() int: units.zero()+twin.zero()+steps.value()\n")
            else:
                (units / "qq.toml").write_text(manifest("units", V, {}) + '[deps]\nsteps = { path = "./sub" }\n')
                (units / "lib.qq").write_text("import steps\nvalue() int: steps.value()\n")
            route = "../target/../../scale"
        (package_dir / "qq.toml").write_text(
            manifest(name, V, {}) + f'[deps]\nscale = {{ path = "{route}" }}\n')
        (package_dir / "lib.qq").write_text("import scale\nvalue() int: scale.value()\n")
        scale = outer / "scale"
        scale.mkdir()
        (scale / "qq.toml").write_text(manifest("scale", V, {}))
        (scale / "lib.qq").write_text(ORIGINAL)
        expected["scale"] = V
    else:
        (units / "qq.toml").write_text(manifest("units", V, {}, '[link]\nc_sources = ["value.c"]\n'))
        (units / "lib.qq").write_text(ORIGINAL)
        (units / "value.c").write_text("int vendor_fixture_value(void) { return 41; }\n")
        declaration += '[allow-unsafe]\nunits = ["extern"]\n'
        (p.app / "src/ffi.qq").write_text(
            'import units\nextern "vendor_fixture_value" native_value() i32 uses io\n'
            'main() i32 uses io mem: if units.value() == 17: native_value() else: native_value() + 10\n'
        )
    p.doc.write_text(declaration)
    p.lock = root / "qq.lock"
    p.cache = p.base / "cache"
    p.config.update(QQ_CACHE=str(p.cache), QQ_CACHE_DIR=str(p.base / "checks"),
                    PATH=os.environ.get("PATH", os.defpath))
    p.sync(**expected)
    package(p, p.qq, root, "vendor", expected={"ok": True, "n": len(expected)})

    app_from_root = p.app.relative_to(root)
    relocated = p.base / "relocated" / root.name
    shutil.copytree(root, relocated)
    if external_alias:
        make_alias(relocated.parent if nested else relocated.parent / ORIGIN)
    p.app = relocated / app_from_root
    p.doc, p.lock = p.app / "qq.toml", relocated / "qq.lock"
    p.registry.rename(p.base / "offline-registry")
    # Package commands use the paired driver. Keep compilation independent of forwarding.
    seed = seed_copy(p.base / "seed", p.qqc)
    forwarding_seed = seed_copy(p.base / "pair", p.qqc, forward_to=p.qq)
    return units, (p.qq, seed), (p.qq, forwarding_seed)


def replay(p, tools, cwd, path, count):
    before = snapshot(p)
    for tool in tools:
        package(p, tool, cwd, "why", path[-1], expected={"ok": True, "path": path})
        package(p, tool, cwd, *LOCKED[0], expected={"ok": True, "n": count, "cached": count, "fetched": 0})
        for operation in "pkg-verify", "vendor", "vendor":
            package(p, tool, cwd, operation, expected={"ok": True, "n": count})
    unchanged(p, before)


def sources(p, tools, cwd, status=17, errors=()):
    entry = (p.app / "src/main.qq").relative_to(cwd).as_posix()
    for tool in tools:
        run_program(p, tool, cwd, "run", "-t", "interp", entry, status=status, errors=errors)


def rejected(p, tools, commands, errors):
    for tool in tools:
        for args in commands:
            package(p, tool, p.app, *args, errors=errors)


def check_local_workspace(p, *, external_alias=False):
    units, compilers, package_tools = relocate(p, workspace=True, external_alias=external_alias)
    p.cache.rename(p.base / "offline-cache")
    root = p.lock.parent
    if (p.app / "qq.lock").exists() or (p.app / "vendor").exists():
        raise AssertionError("workspace wrote a member lock or vendor directory")
    before = snapshot(p)
    for cwd in (p.app, root):
        replay(p, package_tools, cwd, ["units", "scale"], 2)
        sources(p, compilers, cwd)
    output = p.base / "plain-replay.wasm"
    run_program(p, p.qq, root, "build", "-t", "wasm32", "-o", str(output), "apps/app/src/main.qq")
    if output.read_bytes()[:4] != b"\x00asm":
        raise AssertionError("workspace build did not produce WebAssembly")
    # A live parent still resolves a missing transitive path by its original location.
    checkout = root.parent / ORIGIN / "units"
    shutil.copytree(units, checkout)
    for cwd in (p.app, root):
        replay(p, package_tools, cwd, ["units", "scale"], 2)
        sources(p, compilers, cwd)
    # Resolve the detour in the snapshot and select the restored sibling at its original location.
    shutil.rmtree(checkout)
    scale = checkout.with_name("scale")
    shutil.copytree(units.with_name("scale"), scale)
    replay(p, package_tools, root, ["units", "scale"], 2)
    sources(p, compilers, root)
    # A Git checkout preserves the files and lock while dropping this empty directory.
    before = omit_vendor_detour(p, before)
    replay(p, package_tools, root, ["units", "scale"], 2)
    sources(p, compilers, root)
    if os.name == "posix" and not external_alias:
        # The same missing component still matters when the parent checkout exists.
        shutil.copytree(units, checkout)
        (checkout / "detour").rmdir()
        sources(p, compilers, root, status=1, errors=("drift:scale",))
        rejected(p, package_tools, LOCKED[:2], ("drift:scale",))
        shutil.rmtree(checkout)
    (scale / "lib.qq").write_text(EDIT)
    sources(p, compilers, root, status=29)
    rejected(p, package_tools, LOCKED, ("drift:scale",))
    if external_alias:
        # The external symlink is resolved before its parent components.
        (scale / "lib.qq").write_text(ORIGINAL)
        retarget_alias(checkout.parent)
        sources(p, compilers, root, status=1, errors=("drift:scale",))
        rejected(p, package_tools, LOCKED, ("drift:scale",))
    unchanged(p, before)
    if p.cache.exists() or p.registry.exists():
        raise AssertionError("workspace replay recreated an offline cache or registry")


def check_local_workspace_alias(p):
    check_local_workspace(p, external_alias=True)


def check_local_workspace_reentry(p, *, external_alias=False, nested=False, enclosed=None):
    units, compilers, _ = relocate(p, workspace=True, external_alias=external_alias, reentry=True,
                                    nested=nested, enclosed=enclosed)
    count = 4 if enclosed else 2
    p.cache.rename(p.base / "offline-cache")
    root = p.lock.parent
    # With a nested checkout, restoring scale leaves the entire parent of units absent.
    absent = root.parent / ORIGIN if nested else root.parent / ORIGIN / "units"
    scale = absent.with_name("scale")
    before = snapshot(p)
    if not enclosed:
        before = omit_vendor_detour(p, before)

    def check(status, *, interp_errors=(), locked_errors=()):
        sources(p, compilers, root, status=status, errors=interp_errors)
        package(p, p.qq, root, *LOCKED[0], errors=locked_errors,
                expected={"ok": True, "n": count, "cached": count, "fetched": 0})
        for args in LOCKED[1:]:
            package(p, p.qq, root, *args, errors=locked_errors, expected={"ok": True, "n": count})
        unchanged(p, before)
        if os.path.lexists(absent) or p.cache.exists() or p.registry.exists():
            raise AssertionError("replay recreated the absent checkout, cache, or registry")

    check(17)
    original = units.parent if nested else units
    shutil.copytree(original.with_name("scale"), scale)
    check(17)
    drift = ("drift:scale",)
    if enclosed:
        # Both names share a checkout. Use the first in name order, even when declared last.
        # A file at target blocks traversal without changing either package hash.
        for name, status, errors in (("units", 17, ()), ("twin", 1, drift)):
            target = root / "vendor" / name / "target"
            target.write_text("file\n")
            sources(p, compilers, root, status=status, errors=errors)
            target.unlink()
        unchanged(p, before)
    (scale / "lib.qq").write_text(EDIT)
    check(29, locked_errors=drift)
    if external_alias:
        (scale / "lib.qq").write_text(ORIGINAL)
        # The same alias can stop naming a directory before the route crosses "..".
        hop = absent.parent / "routed/hop"
        hop.rmdir()
        hop.write_text("file\n")
        check(1, interp_errors=drift, locked_errors=drift)
        retarget_alias(absent.parent)
        check(1, interp_errors=drift, locked_errors=drift)


def check_local_workspace_enclosed(p):
    check_local_workspace_reentry(p, enclosed="child")


def check_local_direct_enclosed(p):
    check_local_workspace_reentry(p, enclosed="direct")


def check_local_alias_prefix(p):
    # Extra reaches steps through bridge, but it lives outside the checkout.
    # After relocation, via/.. must not make extra look like its parent.
    p.select("old/app")
    old = p.app.parent
    (old / "found/hop").mkdir(parents=True)
    (old / "other/hop").mkdir(parents=True)
    (old / "found/via").symlink_to("../other/hop", target_is_directory=True)
    checkout = "../found/hop/../box/units"
    p.doc.write_text(p.doc.read_text() + f'[deps]\nunits = {{ path = "{checkout}" }}\n'
                     f'steps = {{ path = "{checkout}/./sub" }}\nextra = {{ path = "../found/via/../box" }}\n')
    (p.app / "src/main.qq").write_text(
        "import units\nimport extra\nimport steps\nmain() int: units.zero()+extra.zero()+steps.value()\n")
    (old / "other/box").mkdir()
    (old / "other/box/units").write_text("file\n")
    check_detour(p, (
        ("found/box/units", "units", "", "zero() int: 0\n"),
        ("found/box/units/sub", "steps", '[deps]\nscale = { path = "../src/../../../../scale" }\n',
         "import scale\nvalue() int: scale.value()\n"),
        ("other/box", "extra", '[deps]\nbridge = { path = "../../bridge" }\n', "zero() int: 0\n"),
        ("bridge", "bridge", '[deps]\nsteps = { path = "../found/box/units/sub" }\n', "zero() int: 0\n"),
        ("scale", "scale", "", ORIGINAL),
    ))


def check_local_outer(p):
    # The direct units pin shares the exact path prefix but only outer contains src.
    p.select("old/app")
    (p.app.parent / "hop").mkdir()
    p.doc.write_text(p.doc.read_text() + '[deps]\nouter = { path = "../hop/../box" }\n'
                     'units = { path = "../box/units" }\nsteps = { path = "../box/units/sub" }\n')
    (p.app / "src/main.qq").write_text(
        "import units\nimport outer\nimport steps\nmain() int: units.zero()+outer.zero()+steps.value()\n")
    check_detour(p, (
        ("box", "outer", "", "zero() int: 0\n"),
        ("box/units", "units", "", "zero() int: 0\n"),
        ("box/units/sub", "steps", '[deps]\nscale = { path = "../../src/../../scale" }\n',
         "import scale\nvalue() int: scale.value()\n"),
        ("scale", "scale", "", ORIGINAL),
    ))


def check_detour(p, pkgs):
    old = p.app.parent
    for path, name, deps, body in pkgs:
        folder = old / path
        (folder / "src").mkdir(parents=True)
        (folder / "qq.toml").write_text(manifest(name, V, {}) + deps)
        (folder / "src/lib.qq").write_text(body)
    p.cache = p.base / "cache"
    p.config.update(QQ_CACHE=str(p.cache), QQ_CACHE_DIR=str(p.base / "checks"))
    pins = {name: V for _, name, _, _ in pkgs}
    p.sync(**pins)
    p.cmd("vendor")
    new = p.base / "new"
    shutil.copytree(p.app, new / "app")
    p.app = new / "app"
    p.doc, p.lock = p.app / "qq.toml", p.app / "qq.lock"
    p.cache.rename(p.base / "offline-cache")
    tools = (p.qq, seed_copy(p.base / "seed", p.qqc))
    before = snapshot(p)
    for state in ("missing", "restored", "edited"):
        if state == "restored":
            shutil.copytree(old / "scale", new / "scale")
        if state == "edited":
            (new / "scale/src/lib.qq").write_text(EDIT)
        sources(p, tools, p.app, status=29 if state == "edited" else 17)
        package(p, p.qq, p.app, *LOCKED[0],
                expected={"ok": True, "n": len(pins), "cached": len(pins), "fetched": 0},
                errors=("drift:scale",) if state == "edited" else ())
        unchanged(p, before)


def check_local_workspace_reentry_alias(p):
    check_local_workspace_reentry(p, external_alias=True)


def check_local_workspace_nested(p):
    check_local_workspace_reentry(p, nested=True)


def check_local_workspace_nested_alias(p):
    check_local_workspace_reentry(p, nested=True, external_alias=True)


def check_local_standalone(p):
    units, compilers, package_tools = relocate(p, workspace=False)
    vendor = p.app / "vendor"
    checkout = p.app.parent / ORIGIN / "units"
    saved_cache = p.cache.rename(p.base / "offline-cache")
    before = snapshot(p)
    replay(p, package_tools, p.app, ["units"], 1)
    sources(p, compilers, p.app)
    native = os.name == "posix" and shutil.which("clang", path=p.config["PATH"])
    if native:
        for tool in compilers:
            output = p.base / "native-replay"
            run_program(p, tool, p.app, "build", "-t", "native", "-o", str(output), "src/ffi.qq")
            run_program(p, output, p.app, status=41)
            output.unlink()
            run_program(p, tool, p.app, "run", "-t", "native", "src/ffi.qq", status=41)
    # Updating the lock still needs the declared checkout.
    rejected(p, package_tools, (("sync",),), ("missing:",))
    unchanged(p, before)
    if p.cache.exists() or p.registry.exists():
        raise AssertionError("standalone replay recreated an offline cache or registry")

    shutil.copytree(units, checkout)
    (checkout / "lib.qq").write_text(EDIT)
    sources(p, compilers, p.app, status=29)
    if native:
        (checkout / "value.c").write_text("int vendor_fixture_value(void) { return 53; }\n")
        for tool in compilers:
            run_program(p, tool, p.app, "run", "-t", "native", "src/ffi.qq", status=63)
    rejected(p, package_tools, LOCKED, ("drift:units",))
    unchanged(p, before)
    shutil.rmtree(checkout)

    original_doc = p.doc.read_text()
    p.doc.write_text(original_doc.replace(ORIGIN, "different checkout"))
    changed_doc = snapshot(p)
    rejected(p, package_tools, LOCKED, ("drift:units", "missing:"))
    rejected(p, package_tools, (("why", "units"),), ("drift:units",))
    sources(p, compilers, p.app, status=1, errors=("drift:units", "missing:"))
    unchanged(p, changed_doc)
    p.doc.write_text(original_doc)

    checkout.write_text("expected a directory\n")
    before = snapshot(p)
    rejected(p, package_tools, LOCKED, ("not_dir:",))
    sources(p, compilers, p.app, status=1, errors=("not_dir:", "drift:units"))
    unchanged(p, before)
    checkout.unlink()

    saved_cache.rename(p.cache)
    pin, = (p.cache / "sha256").iterdir()
    cached_source = pin / "lib.qq"
    if cached_source.read_text() != ORIGINAL:
        raise AssertionError("the cache control is missing the pinned source bytes")

    hidden_vendor = vendor.rename(p.base / "hidden-vendor")
    no_vendor = snapshot(p)
    rejected(p, package_tools, LOCKED, ("missing:",))
    sources(p, compilers, p.app, status=1, errors=("missing:", "drift:units"))
    unchanged(p, no_vendor)
    hidden_vendor.rename(vendor)

    (vendor / "units/lib.qq").write_text(EDIT)
    tampered = snapshot(p)
    rejected(p, package_tools, LOCKED, ("vendor_drift:units",))
    sources(p, compilers, p.app, status=1, errors=("vendor_drift:units", "sha_mismatch"))
    unchanged(p, tampered)
    if cached_source.read_text() != ORIGINAL:
        raise AssertionError("vendor validation changed the pinned cache source")


def check_local_types(p, *, workspace=True):
    # Two names for one checkout share its types. Identical copies stay distinct.
    p.select("ws/app" if workspace else "app")
    if workspace:
        p.lock = p.app.parent / "qq.lock"
        (p.app.parent / "qq.toml").write_text('[workspace]\nmembers = ["app"]\n')
    prefix = "../../" if workspace else "../"
    unit = p.base / "units"
    unit.mkdir()
    (unit / "qq.toml").write_text(manifest("units", V, {}))
    (unit / "lib.qq").write_text(ITEM)
    copy = p.base / "copy"
    shutil.copytree(unit, copy)
    aliases = {"first": "units", "left": "units", "right": "./units", "other": "copy"}
    p.doc.write_text(p.doc.read_text() + "[deps]\n" + "".join(
        f'{name} = {{path="{prefix}{directory}"}}\n' for name, directory in aliases.items()))
    p.sync(first=V, left=V, right=V, other=V)
    cases = (("import left\nimport other", "other", 1, ("E116",)), ("import left\nimport right", "right", 17, ()))
    replay_types(p, (unit, copy), cases, skip="first")


def check_local_nested_types(p, *, alias="../outer"):
    p.select()
    leaf = p.base / "outer/inside/leaf"
    leaf.mkdir(parents=True)
    (leaf / "lib.qq").write_text(ITEM)
    (leaf / "qq.toml").write_text(manifest("leaf", V, {}))
    for child in (leaf, leaf.parent):
        deps = f'[deps]\n{child.name} = {{path="./{child.name}"}}\n'
        (child.parent / "qq.toml").write_text(manifest(child.parent.name, V, {}) + deps)
    deps = f'[deps]\nfirst = {{path="{alias}"}}\n' + 'outer = {path="../outer/inside/.."}\n'
    p.doc.write_text(p.doc.read_text() + deps)
    p.sync(first=V, outer=V, inside=V, leaf=V)
    a, b = "import outer/inside/leaf/lib as left", "import leaf as right"
    cases = ((a + "\n" + b, "right", 17, ()), (b + "\n" + a, "right", 17, ()))
    replay_types(p, (leaf.parent.parent,), cases, skip="first")


def replay_types(p, checkouts, cases, *, skip=None):
    p.cmd("vendor")
    if skip:
        (p.lock.parent / "vendor" / skip / "src").mkdir()
    tools = p.qq, seed_copy(p.base / "seed", p.qqc)
    before = snapshot(p)
    for offline in (False, True):
        if offline:
            for path in checkouts:
                path.rename(p.base / ("offline-" + path.name))
            p.cache.rename(p.base / "offline-cache")
        for imports, name, status, errors in cases:
            (p.app / "src/main.qq").write_text(f"{imports}\nmain() int: {name}.read(left.make())\n")
            sources(p, tools, p.app, status, errors)
        unchanged(p, before)
