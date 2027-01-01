#!/usr/bin/env python3
"""Keep module selection independent of whole-package verification."""
import argparse
import json
import tempfile
from pathlib import Path

from pkg_workspace_cases import expect, output

ROOT = Path(__file__).resolve().parents[1]


def check(qq: Path, root: Path) -> None:
    app, pkg = root / "app", root / "fixture"
    app.mkdir()
    src = pkg / "public"
    for folder in ("v1", "v2", "_internal"):
        (src / folder).mkdir(parents=True)
    (app / "qq.toml").write_text('name="app"\n[deps]\nfixture={path="../fixture"}\n')
    (pkg / "qq.toml").write_text('name="fixture"\nversion="1.0.0"\nsrc_dir="public"\n')
    (src / "_internal/log.qq").write_text('emit() uses io: puts("hi")\n')
    (src / "v2/_trace.qq").write_text("probe() int: 0\n")
    data = "const LIMIT=9\ntype Failure=missing\n"
    for version, count in (("v1", 40), ("v2", 41)):
        code = "_hidden() int: 1\npkg helper() int: 2\n"
        code += "".join(f"route{i}() int: {i}\n" for i in range(count))
        (src / version / "routes.qq").write_text(code + data)
    settings = dict(QQ_CACHE=str(root / "cache"), QQ_HOME=str(root / "home"), QQ_STD=str(ROOT / "std"))

    def run(*args, code=0):
        return output(qq, app, settings, *args, code=code)

    def info(*args, code=0):
        return json.loads(run("info", "fixture", *args, "--json", code=code))

    unsynced = {"ok": False, "err": "not_found:fixture"}
    expect(info(code=1), unsynced)
    expect(json.loads(run("sync", "--json"))["n"], 1)
    lock = app / "qq.lock"
    original = lock.read_text()
    pkg.rename(root / "offline")
    meta = info()
    expect(meta["uses"], "io")
    overview = meta.pop("sigs")

    def signatures(path, count):
        functions = [f"{path}.route{i}() int" for i in range(count)]
        return functions + [f"const {path}.LIMIT=9", f"type {path}.Failure=missing"]

    small = signatures("v1/routes", 40)
    full = signatures("v2/routes", 41)
    summary = "v2/routes.* (41 functions, --module v2/routes)"
    expect(overview, small + [summary] + full[-2:])
    expect(run("info", "fixture").splitlines()[1:], overview)
    for path, rows in (("v1/routes", small), ("v2/routes", full)):
        expect(info("--module", path), dict(meta, sigs=rows))
        expect(run("info", "--module", path, "fixture").splitlines()[1:], rows)
    for path in ("routes", "_internal/log", "v2/_trace"):
        expect(info("--module", path, code=1), {"ok": False, "err": f"module_not_found:{path}"})
    expect(lock.read_text(), original)

    # The only IO operation is in a hidden module outside the selection.
    stale = original.replace('effects = "io"', 'effects = "pure"')
    lock.write_text(stale)
    expect(info("--module", "v1/routes", code=1), {"ok": False, "err": "lock_effects_mismatch:fixture=io"})
    expect(lock.read_text(), stale)
    lock.unlink()
    expect(info("--module", "v1/routes", code=1), unsynced)
    expect(lock.exists(), False)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    with tempfile.TemporaryDirectory(prefix="qq-info-modules-") as tmp:
        check(parser.parse_args().qq.resolve(), Path(tmp))
    print("PASS module selection, public signatures and full package verification")
