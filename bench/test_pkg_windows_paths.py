#!/usr/bin/env python3
"""Check Windows package paths under Wine with an existing C: and Z: prefix."""

import argparse
import json
import ntpath
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile
import tomllib


def z_path(path: Path) -> str:
    return "Z:" + path.resolve().as_posix()


def c_path(path: Path, drive_c: Path) -> str:
    return "C:/" + path.relative_to(drive_c).as_posix()


def path_key(path: str) -> str:
    return ntpath.normcase(ntpath.normpath(path))


def package(root: Path, name: str, source: str, dep=None, *, app=False) -> Path:
    path = root / "src" / ("main.qq" if app else "lib.qq")
    path.parent.mkdir(parents=True)
    manifest = f'name = "{name}"\nversion = "1.0.0"\n'
    if app:
        manifest += 'entry = "src/main.qq"\n'
    if dep:
        alias, location = dep
        manifest += f"[deps]\n{alias} = {{ path = {json.dumps(location)} }}\n"
    (root / "qq.toml").write_text(manifest, encoding="utf-8")
    path.write_text(source, encoding="utf-8")
    return path


def unchanged(path: Path, before: bytes, action: str) -> None:
    if path.read_bytes() != before:
        raise AssertionError(f"{action} changed {path}")


def absent(*paths: Path) -> None:
    for path in paths:
        if path.exists():
            raise AssertionError(f"unexpected output at {path}")


def only_workspace_lock(root: Path, lock: Path) -> None:
    found = list(root.rglob("qq.lock"))
    if found != [lock]:
        raise AssertionError(("expected only the workspace lock", lock, found))


def checked_json(run, cwd: Path, *args: str, count: int) -> None:
    report = json.loads(run(cwd, *args, "--json"))
    if report.get("ok") is not True or report.get("n") != count:
        raise AssertionError((args, "expected success with package count", count, report))


def rejected_json(run, cwd: Path, *args: str, error: str) -> None:
    report = json.loads(run(cwd, *args, "--json", code=1))
    if report != {"ok": False, "err": error}:
        raise AssertionError((args, "expected rejection", error, report))


def verify_lock(run, cwd: Path, lock: Path, count: int) -> bytes:
    if not lock.is_file():
        raise AssertionError(f"missing lock at {lock}")
    initial = lock.read_bytes()
    checked_json(run, cwd, "sync", "--locked", count=count)
    checked_json(run, cwd, "pkg-verify", count=count)
    unchanged(lock, initial, "verification")
    return initial


def file_registry_drive_root(run, root: Path, drive_c: Path, mounts: Path) -> None:
    registry = root / "registry"
    registry_units(registry)
    for letter in "qrstuvwxydefghijklmnop":
        if (mounts / f"{letter}::").is_symlink():
            continue
        mount = mounts / f"{letter}:"
        try:
            mount.symlink_to(registry, target_is_directory=True)
        except FileExistsError:
            continue
        break
    else:
        raise AssertionError("Wine prefix has no spare drive letter for the registry")

    drive = letter.upper() + ":/"
    sources = ("file://" + drive, "file:///" + drive, "file://localhost/" + drive)
    try:
        clients = []
        for label, source in zip(("raw", "uri", "localhost"), sources, strict=True):
            app = root / label
            package(app, "app", "import units\nmain() int: units.value()\n", app=True)
            with (app / "qq.toml").open("a", encoding="utf-8") as manifest:
                manifest.write('[deps]\nunits="1.0.0"\n')
            settings = {"QQ_REGISTRY": source, "QQ_CACHE": c_path(root / f"cache-{label}", drive_c)}
            report = json.loads(run(app, "sync", "--json", settings=settings))
            if not report["ok"] or report["fetched"] != 1:
                raise AssertionError((source, "expected one registry fetch", report))
            clients.append((app, settings, (app / "qq.lock").read_bytes()))
        if clients[0][2] != clients[1][2]:
            raise AssertionError("drive root spellings produced different locks")
        pin = tomllib.loads(clients[2][2].decode())["pkg"][0]["source"]
        expected = f"registry:{sources[2].rstrip('/')}#units@1.0.0"
        if pin != expected:
            raise AssertionError(("wrong registry pin", expected, pin))

        offline = registry.rename(root / "offline")
        for app, settings, before in clients:
            for source in sources:
                settings["QQ_REGISTRY"] = source
                replay = json.loads(run(app, "sync", "--locked", "--json", settings=settings))
                if not replay["ok"] or replay["cached"] != 1 or replay["fetched"] != 0:
                    raise AssertionError((source, "expected one cache hit and no fetches", replay))
                run(app, "run", "-t", "interp", code=17, settings=settings)
            settings["QQ_REGISTRY"] = sources[2] + "other"
            drift = json.loads(run(app, "sync", "--locked", "--json", code=1, settings=settings))
            if drift != {"ok": False, "err": "drift:units"}:
                raise AssertionError((app, "expected drift:units", drift))
            unchanged(app / "qq.lock", before, "replay")
        offline.rename(registry)
        app, _, before = clients[2]
        repair = {"QQ_REGISTRY": sources[1], "QQ_CACHE": c_path(root / "repair", drive_c)}
        report = json.loads(run(app, "sync", "--json", settings=repair))
        if report != {"ok": True, "n": 1, "cached": 0, "fetched": 1}:
            raise AssertionError(("expected one fresh fetch during repair", report))
        unchanged(app / "qq.lock", before, "repair")
    finally:
        mount.unlink()


def workspace_add(run, root: Path, units: Path, location: str) -> None:
    app = root / "apps" / "app"
    nested = app / "src" / "nested"
    package(app, "app", "import units\nmain() int: units.value()\n", app=True)
    nested.mkdir()
    manifest = root / "qq.toml"
    workspace = b'[workspace]\nmembers = ["apps/app"]\n'
    manifest.write_bytes(workspace)
    arg = os.path.relpath(units, nested).replace(os.sep, "/") if location == "relative" else location
    added = json.loads(run(nested, "add", arg, "--json"))
    if added.get("ok") is not True or [pin["name"] for pin in added["pkgs"]] != ["units"]:
        raise AssertionError(("expected only units after add", added))
    unchanged(manifest, workspace, "add")
    member = tomllib.loads((app / "qq.toml").read_text(encoding="utf-8"))
    source = member["deps"]["units"]["path"]
    expected = z_path(units) if location == "relative" else location
    if path_key(ntpath.join(z_path(app), source)) != path_key(expected):
        raise AssertionError(("wrong workspace dependency path", app, source, expected))
    lock = root / "qq.lock"
    before = verify_lock(run, nested, lock, 1)
    only_workspace_lock(root, lock)
    run(app, "run", "-t", "interp", code=17)
    unchanged(lock, before, "run")


def direct_absolute(run, app: Path, location: str) -> None:
    package(app, "app", "import units\nmain() int: units.value()\n", ("units", location), app=True)
    checked_json(run, app, "sync", count=1)
    lock = app / "qq.lock"
    before = verify_lock(run, app, lock, 1)
    run(app, "run", "-t", "interp", code=17)
    unchanged(lock, before, "run")


def registry_units(registry: Path) -> Path:
    units = registry / "pkgs" / "units-1.0.0"
    package(units, "units", "value() int: 17\n")
    (registry / "index").mkdir()
    (registry / "index/units.toml").write_text(
        '[[version]]\nnum="1.0.0"\nsource="dir:pkgs/units-1.0.0"\ndeps=[]\n', encoding="utf-8")
    return units


def vendored_source_root_case(run, root: Path, drive_c: Path) -> None:
    registry, workspace = root / "registry", root / "workspace"
    units, app = registry_units(registry), workspace / "worker"
    actual = units / "Code/Nested"
    actual.parent.mkdir()
    (units / "src").rename(actual)
    with (units / "qq.toml").open("a", encoding="utf-8") as manifest:
        manifest.write('src="code/nested"\n')
    source = package(app, "worker", "import units\nmain() int: units.value()\n", app=True)
    source.parent.rename(app / "app")
    (app / "qq.toml").write_text(
        'name="worker"\nversion="1.0.0"\nsrc="app"\nentry="app/main.qq"\n[deps]\nunits="1.0.0"\n', encoding="utf-8")
    (workspace / "qq.toml").write_text('[workspace]\nmembers=["worker"]\n', encoding="utf-8")
    settings = {"QQ_REGISTRY": "file://" + c_path(registry, drive_c), "QQ_CACHE": c_path(root / "warm", drive_c)}
    lock = workspace / "qq.lock"
    checked_json(lambda *args: run(*args, settings=settings), app, "sync", count=1)
    before = lock.read_bytes()
    run(app, "run", "-t", "interp", code=17, settings=settings)
    checked_json(lambda *args: run(*args, settings=settings), app, "vendor", count=1)
    vendored = workspace / "vendor/units/Code/Nested/lib.qq"
    if not vendored.is_file():
        raise AssertionError(f"missing vendored source at {vendored}")
    registry.rename(root / "offline")
    settings["QQ_CACHE"] = c_path(root / "cold", drive_c)
    run(app, "run", "-t", "interp", code=17, settings=settings)
    unchanged(lock, before, "offline run")
    absent(app / "qq.lock")


def rooted_cache(run, check_error, root: Path, drive_c: Path) -> None:
    registry, app = root / "registry", root / "app"
    registry_units(registry)
    package(app, "app", "import units\nmain() int: units.value()\n", app=True)
    with (app / "qq.toml").open("a", encoding="utf-8") as manifest:
        manifest.write('[deps]\nunits="1.0.0"\n')

    base = c_path(root, drive_c)
    missing = f"{base}/missing//../cache"
    expected = f"not_dir:{base}/missing"
    config = {"QQ_REGISTRY": f"file://{c_path(registry, drive_c)}", "QQ_CACHE": missing}
    report = json.loads(run(app, "sync", "--json", code=1, settings=config))
    if report != {"ok": False, "err": expected}:
        raise AssertionError(("expected cache path rejection", expected, report))
    lock = app / "qq.lock"
    absent(root / "missing", root / "cache", lock)
    config["QQ_CACHE"] = f"C:/windows//../{base[3:]}/cache"
    report = json.loads(run(app, "sync", "--json", settings=config))
    cache = root / "cache/sha256"
    if not report["ok"] or report["n"] != 1 or not cache.is_dir():
        raise AssertionError(("expected one package in cache", cache, report))
    before = lock.read_bytes()
    registry.rename(root / "offline")
    rooted = f"{base[2:]}/cache"
    for spelling in (config["QQ_CACHE"], f"C:/..{rooted}", rooted, rooted.replace("/", "\\")):
        config["QQ_CACHE"] = spelling
        run(app, "run", "-t", "interp", "src/main.qq", code=17, settings=config)
    config["QQ_CACHE"] = missing
    check_error(app, "not_dir:", settings=config)
    absent(root / "missing")
    unchanged(lock, before, "cache path rejection")


def transitive_cross_drive(run, root: Path, drive_c: Path, c_tmp: Path) -> None:
    units, bridge, app = c_tmp / "cross-units", root / "bridge", root / "app"
    leaf = package(units, "units", "value() int: 17\n")
    absolute = c_path(units, drive_c)
    package(bridge, "bridge", "import units\nvalue() int: units.value()\n",
            ("units", absolute.replace("/", "\\")))
    package(app, "app", "import bridge\nmain() int: bridge.value()\n",
            ("bridge", "../bridge"), app=True)

    checked_json(run, app, "sync", count=2)
    lock = app / "qq.lock"
    before = verify_lock(run, app, lock, 2)
    pins = {pin["name"]: pin for pin in tomllib.loads(before.decode("utf-8"))["pkg"]}
    if set(pins) != {"bridge", "units"} or pins["bridge"]["deps"] != ["units"]:
        raise AssertionError(("expected bridge to depend on units", pins))
    source = pins["units"]["source"]
    if not source.startswith("path:") or path_key(source[5:]) != path_key(absolute):
        raise AssertionError(("wrong transitive source", absolute, source))
    run(app, "run", "-t", "interp", code=17)
    leaf.write_text("value() int: 23\n", encoding="utf-8")
    run(app, "run", "-t", "interp", code=23)
    rejected_json(run, app, "sync", "--locked", error="drift:units")
    unchanged(lock, before, "run or locked sync")
    checked_json(run, app, "sync", count=2)
    if verify_lock(run, app, lock, 2) == before:
        raise AssertionError("sync did not update the live digest")
    checked_json(run, app, "vendor", count=2)
    vendored = app / "vendor" / "units" / "src" / "lib.qq"
    if vendored.read_bytes() != leaf.read_bytes():
        raise AssertionError(("vendored source differs from live file", vendored, leaf))
    verify_lock(run, app, lock, 2)


def vendor_inside_source(run, root: Path) -> None:
    package(root, "units", "value() int: 17\n")
    app = root / "app"
    location = z_path(root).replace("/", "\\")
    package(app, "app", "main() int: 0\n", ("units", location), app=True)
    checked_json(run, app, "sync", count=1)
    lock = app / "qq.lock"
    before = lock.read_bytes()
    rejected_json(run, app, "vendor", error="vendor_inside_source:units")
    absent(app / "vendor")
    if verify_lock(run, app, lock, 1) != before:
        raise AssertionError("vendor rewrote the lock")


def reject_drive_relative_add(run, app: Path) -> None:
    package(app, "app", "main() int: 0\n", app=True)
    package(app / "units", "units", "value() int: 17\n")
    manifest, lock = app / "qq.toml", app / "qq.lock"
    checked_json(run, app, "sync", count=0)
    before = manifest.read_bytes()
    absent(lock)
    for location in ("C:units", "path:C:units"):
        rejected_json(run, app, "add", location, error="path_drive_relative")
        unchanged(manifest, before, "rejected add")
        absent(lock)


def reject_drive_relative_manifest(run, check_error, app: Path) -> None:
    package(app, "app", "main() int: 0\n", ("units", "C:units"), app=True)
    package(app / "units", "units", "value() int: 17\n")
    manifest = app / "qq.toml"
    before = manifest.read_bytes()
    rejected_json(run, app, "sync", error="bad_spec:units")
    check_error(app, "bad_spec:units")
    unchanged(manifest, before, "rejected manifest")
    absent(app / "qq.lock")


def reject_drive_relative_pin(run, check_error, root: Path) -> None:
    package(root / "units", "units", "value() int: 17\n")
    app = root / "app"
    package(app, "app", "import units\nmain() int: units.value()\n", ("units", "../units"), app=True)
    checked_json(run, app, "sync", count=1)
    lock = app / "qq.lock"
    original = lock.read_bytes()
    invalid = original.replace(b'"path:../units"', b'"path:C:units"')
    if invalid == original:
        raise AssertionError(("expected relative path pin in lock", original))
    lock.write_bytes(invalid)
    rejected_json(run, app, "sync", "--locked", error="lock_bad_path:units")
    check_error(app, "lock_bad_path:units")
    unchanged(lock, invalid, "locked sync")


def workspace_member_identity(run, check_error, root: Path, duplicate: bool) -> None:
    app = root / "Apps" / "App"
    package(root / "units", "units", "value() int: 17\n")
    app_source = ('import units\nmain() int: units.value()\n'
                  'test "member uses units": assert(units.value() == 17)\n')
    package(app, "app", app_source, ("units", "../../units"), app=True)
    manifest, lock = root / "qq.toml", root / "qq.lock"
    member = "Apps/App" if duplicate else "apps/app"
    contents = f'[workspace]\nmembers = ["{member}"]\n'.encode()
    manifest.write_bytes(contents)
    checked_json(run, app / "src", "sync", count=1)
    before = verify_lock(run, root, lock, 1)
    run(app, "run", "-t", "interp", code=17)
    report = json.loads(run(root, "test", "--workspace", "-t", "interp", "--json"))
    if not (report["total"] == report["passed"] == 1):
        raise AssertionError(("expected one passing workspace test", report))
    unchanged(manifest, contents, "workspace test")
    if duplicate:
        contents = b'[workspace]\nmembers = ["Apps/App", "apps/app"]\n'
        manifest.write_bytes(contents)
        error = "workspace_duplicate_member:apps/app"
        rejected_json(run, root, "sync", "--locked", error=error)
        check_error(app, error)
        unchanged(manifest, contents, "duplicate member rejection")
    unchanged(lock, before, "workspace checks")
    only_workspace_lock(root, lock)


def check(qq: Path, qqc: Path | None, wine: str, prefix: Path, sdk: Path, root: Path, c_tmp: Path) -> bool:
    drive_c = prefix / "drive_c"
    # A short cache path keeps staged copy paths within the Windows path limit.
    env = dict(PATH=os.environ.get("PATH", os.defpath), HOME=os.environ.get("HOME", str(root)),
               WINEPREFIX=str(prefix), WINEDEBUG="-all", QQ_STD=z_path(sdk),
               QQ_HOME=z_path(root / "home"), QQ_CACHE=c_path(c_tmp / "cache", drive_c), QQ_NO_CACHE="1")

    def invoke(exe: Path, cwd: Path, *args: str, code: int = 0, error: str = "",
               settings: dict[str, str] | None = None) -> str:
        result = subprocess.run([wine, str(exe), *args], cwd=cwd, env=env if settings is None else env | settings,
                                text=True, capture_output=True, timeout=60)
        # A shared wineserver can print this warning after a previous client exits.
        stderr = [line for line in result.stderr.splitlines() if not re.fullmatch(
            r"wine client error:[0-9a-f]+: sendmsg: Socket operation on non-socket", line
        )]
        if result.returncode != code or (not error and stderr):
            raise AssertionError((exe.name, args, "expected exit", code, result.returncode,
                                  result.stdout.strip(), result.stderr.strip()))
        if error and error not in result.stdout and not any(error in line for line in stderr):
            raise AssertionError((exe.name, "missing expected error", error, result))
        return result.stdout

    def run(cwd: Path, *args: str, code: int = 0, settings: dict[str, str] | None = None) -> str:
        output = invoke(qq, cwd, *args, code=code, settings=settings)
        if qqc and args[0] == "run":
            invoke(qqc, cwd, *args, code=code, settings=settings)
        return output

    def check_error(cwd: Path, error: str, *, settings: dict[str, str] | None = None) -> None:
        for tool in (qq, qqc) if qqc else (qq,):
            invoke(tool, cwd, "check", "src/main.qq", code=1, error=error, settings=settings)

    units, drive_units = root / "units", c_tmp / "direct-units"
    package(units, "units", "value() int: 17\n")
    package(drive_units, "units", "value() int: 17\n")
    forward = z_path(units)
    cases = (
        ("workspace add relative from a member subdirectory",
         lambda: workspace_add(run, root / "relative-workspace", units, "relative")),
        ("workspace add drive-qualified from a member subdirectory",
         lambda: workspace_add(run, root / "drive-workspace", drive_units,
                               c_path(drive_units, drive_c).replace("/", "\\"))),
        ("direct drive-qualified path with forward slashes",
         lambda: direct_absolute(run, root / "direct-forward", forward)),
        ("direct drive-qualified path with backslashes",
         lambda: direct_absolute(run, root / "direct-back", forward.replace("/", "\\"))),
        ("drive-rooted path uses the declaring drive",
         lambda: direct_absolute(run, root / "direct-rooted", forward[2:].replace("/", "\\"))),
        ("local file URI spellings of a drive root resolve and replay offline",
         lambda: file_registry_drive_root(run, c_tmp / "registry-drive-root", drive_c, prefix / "dosdevices")),
        ("root-relative cache paths keep the current volume",
         lambda: rooted_cache(run, check_error, c_tmp / "cache-roots", drive_c)),
        ("transitive cross-drive lock and live edit",
         lambda: transitive_cross_drive(run, root / "transitive", drive_c, c_tmp)),
        ("drive-qualified vendor source containment",
         lambda: vendor_inside_source(run, root / "containing-units")),
        ("drive-relative add leaves package files unchanged",
         lambda: reject_drive_relative_add(run, c_tmp / "invalid-add")),
        ("drive-relative manifest cannot create a lock",
         lambda: reject_drive_relative_manifest(run, check_error, c_tmp / "invalid-manifest")),
        ("drive-relative pin is rejected before locked sync",
         lambda: reject_drive_relative_pin(run, check_error, root / "invalid-pin")),
        ("workspace member resolves on-disk case",
         lambda: workspace_member_identity(run, check_error, c_tmp / "member-case", False)),
        ("case variants of one workspace directory are rejected",
         lambda: workspace_member_identity(run, check_error, c_tmp / "member-repeat", True)),
        ("offline source root uses the verified directory spelling",
         lambda: vendored_source_root_case(run, c_tmp / "source-root-case", drive_c)),
    )
    ok = True
    for label, case in cases:
        try:
            case()
        except (AssertionError, subprocess.TimeoutExpired) as failure:
            print(f"FAIL {label}\n  {failure}", flush=True)
            ok = False
        else:
            print(f"PASS {label}", flush=True)
    return ok


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True, help="Windows qq executable")
    parser.add_argument("--qqc", type=Path, help="optional Windows Stage 0 executable for parity")
    parser.add_argument("--wine-prefix", type=Path, required=True, help="initialized prefix with C: and Z: mounts")
    parser.add_argument("--wine", default=shutil.which("wine64") or "/usr/lib/wine/wine64")
    parser.add_argument("--std", type=Path, default=Path(__file__).resolve().parents[1] / "std")
    parser.add_argument("--temp-dir", type=Path, help="parent directory for temporary projects on Z:")
    args = parser.parse_args()
    prefix = args.wine_prefix.resolve()
    drive_c = prefix / "drive_c"
    if not args.qq.is_file() or not (args.std / "math.qq").is_file() or not shutil.which(args.wine):
        parser.error("provide a Windows qq executable, SDK std directory, and Wine")
    if args.qqc and not args.qqc.is_file():
        parser.error("provide an existing Windows Stage 0 executable")
    mounts = prefix / "dosdevices"
    if not drive_c.is_dir() or (mounts / "c:").resolve() != drive_c or (mounts / "z:").resolve() != Path("/"):
        parser.error("the existing Wine prefix must map C: to drive_c and Z: to /")
    with tempfile.TemporaryDirectory(prefix="qq-pkg-windows-paths-", dir=args.temp_dir) as z_tmp:
        with tempfile.TemporaryDirectory(prefix="qq-pkg-cross-drive-", dir=drive_c) as c_tmp:
            qqc = args.qqc.resolve() if args.qqc else None
            ok = check(args.qq.resolve(), qqc, args.wine, prefix, args.std, Path(z_tmp).resolve(), Path(c_tmp))
    raise SystemExit(0 if ok else 1)


if __name__ == "__main__":
    main()
