#!/usr/bin/env python3
"""Compare package listings and signatures with the cached source used by sync."""
import argparse
import json
import subprocess
import tempfile
from pathlib import Path

import pkg_sdk_contracts
from pkg_workspace_cases import expect

ROOT = Path(__file__).resolve().parents[1]


def zero_valid(qq: Path, root: Path) -> None:
    for name, decl in (("point", "pub struct Point: x uint"), ("ready", "pub enum Ready: no yes")):
        for prefix, effect, other in (("", "pure", "trust"), ("@zero_valid\n", "trust", "pure")):
            base = root / name / effect
            run, lock = pkg_sdk_contracts._fixture(qq, base, ROOT / "std", prefix + decl, effect)
            original = lock.read_text()
            line = f'effects = "{effect}"'
            expect(original.splitlines().count(line), 1)
            stale = original.replace(line, f'effects = "{other}"')
            lock.write_text(stale)
            expect(run("info", "fixture", code=1), {"ok": False, "err": f"lock_effects_mismatch:fixture={effect}"})
            expect(lock.read_text(), stale)
            expect(run("tidy", "--allow-effects", effect), {"ok": True, "n": 1})
            expect(lock.read_text(), original)


def check(qq: Path, root: Path) -> None:
    app, pkg, cache = root / "app", root / "fixture", root / "cache"
    app.mkdir()
    (pkg / "src").mkdir(parents=True)
    (pkg / "qq.toml").write_text('name="fixture"\nversion="1.0.0"\n')
    (pkg / "src/lib.qq").write_text("val() uint: 7\n")
    (pkg / "src/helpers.qq").write_text('_emit() uses io: puts("hi")\n')
    (app / "qq.toml").write_text('name="app"\n[deps]\nalpha={path="../fixture"}\nomega={path="../fixture"}\n')
    settings = dict(QQ_CACHE=str(cache), QQ_HOME=str(root / "home"), QQ_STD=str(ROOT / "std"))

    def run(*args, code=0):
        r = subprocess.run([qq, *args], cwd=app, env=settings, capture_output=True, text=True, timeout=30)
        diagnostic = code != 0 and "--json" not in args
        if r.returncode != code or (r.stdout if diagnostic else r.stderr):
            raise AssertionError((args, r))
        if diagnostic:
            return r.stderr
        return json.loads(r.stdout) if "--json" in args else r.stdout

    def reject(*args):
        data = run(*args, "--json", code=1)
        if data.get("ok") is not False or data.keys() != {"ok", "err"}:
            raise AssertionError(data)
        expect(run(*args, code=1), f'err {data["err"]}\n')
        return data["err"]

    expect(run("sync", "--json")["n"], 2)
    entry, = (cache / "sha256").iterdir()
    sha = entry.name[:12]
    rows = [dict(name=name, ver="1.0.0", sha=sha, uses="io") for name in ("alpha", "omega")]
    expect(run("list", "--json"), rows)
    text = f"alpha 1.0.0 io {sha}\nomega 1.0.0 io {sha}\n"
    expect(run("list"), text)
    info = ("info", "omega")
    expect(run(*info, "--json"), dict(rows[1], sha256=entry.name, sigs=["lib.val() uint"]))
    expect(run(*info), f"omega@1.0.0 sha={sha} uses=io\nlib.val() uint\n")

    # A cold list can still read the lock. Info needs source for signatures.
    settings["QQ_CACHE"] = str(root / "cold")
    expect(run("list", "--json"), [dict(row, cached=False) for row in rows])
    expect(run("list"), text.replace(sha, sha + " [uncached]"))
    expect(reject(*info), "cache_missing")
    settings["QQ_CACHE"] = str(cache)

    # Both aliases share a tree. Check the second record before printing the first.
    lock = app / "qq.lock"
    original = lock.read_text()
    head, key, tail = original.rpartition('effects = "io"')
    if not key:
        raise AssertionError(original)
    changed = head + 'effects = "pure"' + tail
    lock.write_text(changed)
    for args in (("list",), info, ("pkg-verify",), ("sync", "--locked")):
        expect(reject(*args), "lock_effects_mismatch:omega=io")
        expect(lock.read_text(), changed)

    lock.write_text(original)
    (entry / "src/lib.qq").write_text("val() uint: 8\n")
    for args in (("list",), info):
        error = reject(*args)
        if not error.startswith("sha_mismatch:"):
            raise AssertionError((args, error))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    with tempfile.TemporaryDirectory(prefix="qq-pkg-effects-") as tmp:
        qq = parser.parse_args().qq.resolve()
        check(qq, Path(tmp))
        zero_valid(qq, Path(tmp) / "zero")
        pkg_sdk_contracts.check(qq, Path(tmp) / "contracts", ROOT / "std")
    print("PASS cached effects, aliases, signatures and cold list in text and JSON")
