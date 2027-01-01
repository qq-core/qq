"""Check vendor destinations and cache paths with read-only package queries."""
import json
import os
from pathlib import Path
import tempfile

from pkg_mvs_fixture import V, manifest, run
from pkg_vendor_local import ORIGINAL, check_detour


def check_local_order(p):
    # Both candidates can cover child after relocation. At equal depth the
    # first pin wins even though the other path uses a shorter spelling.
    p.select("old/app")
    old = p.app.parent
    (old / "long").mkdir()
    (old / "other/hop").mkdir(parents=True)
    (old / "x").symlink_to("other/hop", target_is_directory=True)
    (old / "box/pass").mkdir(parents=True)
    (old / "other/box").mkdir()
    (old / "other/box/pass").write_text("file\n")
    p.doc.write_text(p.doc.read_text() + '[deps]\na = { path = "../long/../box" }\n'
                     'b = { path = "../x/../box" }\nchild = { path = "../box/child" }\n')
    (p.app / "src/main.qq").write_text("import child\nmain() int: child.value()\n")
    child = ("child", '[deps]\nscale = { path = "../pass/../../scale" }\n',
             "import scale\nvalue() int: scale.value()\n")
    check_detour(p, (
        ("box", "a", "", "zero() int: 0\n"),
        ("other/box", "b", "", "zero() int: 0\n"),
        ("box/child", *child),
        ("other/box/child", *child),
        ("scale", "scale", "", ORIGINAL),
    ))


def config(p, cold):
    if not cold:
        return p.config
    # Each command starts independently, even if another one populated a cache.
    base = Path(tempfile.mkdtemp(dir=p.base))
    return dict(p.config, QQ_CACHE=str(base / "cache"), QQ_CACHE_DIR=str(base / "checks"))


def command(p, *args, cwd=None, cold=False, fail="", tool=None):
    before = p.snapshot()
    result = run(tool or p.qq, args, cwd or p.app, config(p, cold))
    if result.returncode != int(bool(fail)) or result.stderr:
        raise AssertionError(result)
    row = json.loads(result.stdout)
    if row.get("ok") != (not fail) or (fail and row.get("err") != fail):
        raise AssertionError((args, fail, row))
    if before != p.snapshot():
        raise AssertionError((args, "rewrote manifest or lock"))
    return row


def workspace_output(p):
    # Build from a member whose local dependency contains the workspace.
    for relative, allowed in (("suite", False), ("ignored/target/suite", True)):
        p.select(f"{relative}/app")
        ws = p.app.parent
        library = ws.parent.parent if allowed else ws
        source = p.app.relative_to(library)
        p.lock = ws / "qq.lock"
        p.config.update(QQ_CACHE=str(p.base / "outside-cache"), QQ_CACHE_DIR=str(p.base / "outside-checks"))
        workspace = '[workspace]\nmembers=["app"]\n'
        if library != ws:
            ws.joinpath("qq.toml").write_text(workspace)
        library.joinpath("qq.toml").write_text(manifest("suite", V, {}, workspace if library == ws else ""))
        (p.app / "src/main.qq").write_text("main() int: 0\n")
        dep = "/".join([".."] * len(source.parts))
        p.doc.write_text(manifest("app", V, {"common": V}) + f'suite={{path="{dep}"}}\n')
        p.sync(common=V, suite=V)
        if not allowed:
            command(p, "vendor", cwd=p.app / "src", fail="vendor_inside_source:suite")
            if (ws / "vendor").exists():
                raise AssertionError(("vendor wrote inside a source package", ws))
        else:
            for _ in range(2):
                row = command(p, "vendor", cwd=p.app / "src")
                if row != {"ok": True, "n": 2}:
                    raise AssertionError(("nested vendor output", row))
            entries = {entry.name for entry in (ws / "vendor").iterdir()}
            if entries != {"common", "suite"}:
                raise AssertionError(("nested vendor contents", entries))
        command(p, "sync", "--locked", cwd=p.app / "src")


def cache_output(p):
    p.select()
    p.doc.write_text('[deps]\nunits={path="../units"}\n')
    (p.app / "src/main.qq").write_text("import units\nmain() int: units.value()\n")
    units = p.base / "units"
    units.mkdir()
    (units / "qq.toml").write_text(manifest("units", V, {}))
    (units / "lib.qq").write_text("value() int: 9\n")
    for cache, error in (
        (str(units / ".cache"), "cache_inside_source"),
        (f"{units}/target//../leak", f"not_dir:{(units / 'target').as_posix()}"),
        (f"{units}/.git///./../leak", f"not_dir:{(units / '.git').as_posix()}"),
        ("../units/targeted/cache", "cache_inside_source"),
    ):
        p.config["QQ_CACHE"] = cache
        p.cmd("sync", fail=error)
        if (p.app / cache).exists():
            raise AssertionError(("unexpected cache directory", cache))
    for name in ("target", ".git", "targeted", "leak"):
        if (units / name).exists():
            raise AssertionError(("sync wrote inside the dependency", units / name))
    sibling = p.base / "units-sibling"
    p.config["QQ_CACHE"] = f"{sibling}/missing/../cache"
    error = f"not_dir:{(sibling / 'missing').as_posix()}"
    command(p, "cache", "dir", fail=error)
    p.cmd("sync", fail=error)
    if sibling.exists():
        raise AssertionError(("invalid cache path created a parent", sibling))
    (sibling / "anchor").mkdir(parents=True)
    p.config["QQ_CACHE"] = f"{sibling}/anchor//../cache"
    p.sync(units=V)
    if not (sibling / "cache/sha256").is_dir():
        raise AssertionError(("missing sibling cache", sibling))
    old = p.lock.read_bytes()
    p.config["QQ_CACHE"] = str(units / "target/cache")
    p.sync(units=V)
    if p.lock.read_bytes() != old:
        raise AssertionError(("moving the cache changed the lock", p.lock))
    if not (units / "target/cache/sha256").is_dir():
        raise AssertionError(("missing target cache", units))
    p.config["QQ_CACHE"] = f"{units}/target//../leak"
    p.cmd("sync", fail="cache_inside_source")
    if (units / "leak").exists():
        raise AssertionError(("sync wrote outside the target directory", units))


def cache_pinned(p):
    p.select(common=V)
    p.sync(common=V)
    p.registry.rename(p.base / "offline")
    p.config["QQ_CACHE"] = f"{p.app}/src//../cache"
    p.sync(common=V)
    p.check()
    p.config["QQ_CACHE"] = "cache"
    p.check()
    src = p.app / "src"
    before = p.snapshot()
    pin, = (p.cache / "sha256").iterdir()
    for empty_base in (False, True):
        cache = src / "cache"
        if empty_base:
            (cache / "sha256").mkdir(parents=True)
        expected = f"missing:{(cache / 'sha256' / pin.name).as_posix()}" if empty_base else "cache_missing"
        command(p, "sync", "--locked", cwd=src, fail=expected)
        for tool in p.qq, p.qqc:
            result = run(tool, ("check", "main.qq"), src, p.config)
            if result.returncode != 1 or result.stderr:
                raise AssertionError(("missing pinned cache", result))
            message = json.loads(result.stdout)["errors"][0]["msg"]
            prefix, _, path_and_hint = message.partition("Searched package cache ")
            if "cache_missing" not in prefix or not path_and_hint:
                raise AssertionError(("missing cache path in diagnostic", result))
            reported, length = json.JSONDecoder().raw_decode(path_and_hint)
            if os.name == "nt":
                reported = reported.removeprefix("\\\\?\\")
            if Path(reported) != cache:
                raise AssertionError(("wrong cache path", cache, result))
            if path_and_hint[length:] != ". Use an absolute QQ_CACHE when switching directories.":
                raise AssertionError(("unexpected cache hint", result))
        if cache.exists() != empty_base:
            raise AssertionError(("cache lookup changed the directory", cache, empty_base))
    p.config["QQ_CACHE"] = str(p.cache)
    for tool in p.qq, p.qqc:
        result = run(tool, ("check", "main.qq"), src, p.config)
        if result.returncode or result.stderr:
            raise AssertionError(("absolute pinned cache", result))
    if p.snapshot() != before:
        raise AssertionError("cache lookup changed the manifest or lock")
    if os.name != "nt":
        alias = p.base / "linked-cache"
        alias.symlink_to(p.cache, target_is_directory=True)
        p.config["QQ_CACHE"] = str(alias)
        command(p, "sync", fail=f"symlink:{alias}")
