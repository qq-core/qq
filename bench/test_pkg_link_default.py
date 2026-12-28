#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise default target selection with audited C inputs in a workspace."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import shlex
import subprocess
import sys
import tempfile


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check(qq: Path, root: Path, std: Path) -> None:
    ws = root / "workspace"
    ws.mkdir()
    (ws / "qq.toml").write_text('[workspace]\nmembers = ["linked", "devonly", "plain"]\n')

    def bundle(name, value):
        path = root / name
        (path / "src").mkdir(parents=True)
        (path / "qq.toml").write_text(
            f'name = "{name}"\n[link]\nc_sources = ["support.c"]\npkg_config = ["qq-default-{name}"]\n'
        )
        (path / "support.c").write_text(f"int qq_default_answer(void) {{ return {value}; }}\n")
        (path / "src/lib.qq").write_text(
            'extern "qq_default_answer" c_answer() i32\npub answer() i32 uses mem: c_answer()\n'
        )
        return path, f'{name} = {{ path = "../../{name}" }}\n[allow-unsafe]\n{name} = ["mem", "extern"]\n'

    def member(name, manifest, entry):
        project = ws / name
        (project / "src").mkdir(parents=True)
        (project / "qq.toml").write_text(f'name = "{name}"\n' + manifest)
        (project / "src/main.qq").write_text(entry)
        return project

    bridge, dep = bundle("bridge", 17)
    linked = member(
        "linked", "[deps]\n" + dep,
        'import bridge\nmain() int uses mem: if bridge.answer()==17: 0 else: 1\n'
        'test "linked": assert(bridge.answer()==17)\n',
    )
    _, dev_dep = bundle("devbridge", 23)
    dev = member("devonly", "[dev-deps]\n" + dev_dep, "main():\n _=0\n")
    (dev / "src/dev_test.qq").write_text('import devbridge\ntest "dev link": assert(devbridge.answer()==23)\n')
    plain = member("plain", "", 'main():\n _=0\ntest "plain": assert(2+2==4)\n')

    tools = root / "tools"
    tools.mkdir()
    config = tools / "pkg-config"
    calls = root / "pkg-config.calls"
    config.write_text(f"#!/bin/sh\nprintf '%s\\n' \"$*\" >> {shlex.quote(str(calls))}\n")
    config.chmod(0o755)
    temp = root / "tmp"
    temp.mkdir()
    settings = dict(os.environ, QQ_STD=str(std), QQ_HOME=str(root / "home"), QQ_CACHE=str(root / "cache"),
                    QQ_CACHE_DIR=str(root / "checks"), TMPDIR=str(temp), QQ_NO_CACHE="1")
    settings["PATH"] = os.pathsep.join([str(tools), *os.get_exec_path()])

    def run(*args, cwd=ws, code=0):
        proc = subprocess.run([qq, *args], cwd=cwd, env=settings, capture_output=True, text=True, timeout=60)
        require(proc.returncode == code, (args, proc.returncode, proc.stdout, proc.stderr))
        return proc

    def build_target(project, output):
        receipt = json.loads(run("build", "--receipt", "-", "-o", str(output), cwd=project).stdout)
        require(not receipt["backend_verified"], receipt)
        require(receipt["artifact_sha256"] == hashlib.sha256(output.read_bytes()).hexdigest(), receipt)
        return receipt["target"]

    run("sync", "--json")
    lock = (ws / "qq.lock").read_bytes()
    plain_target = build_target(plain, root / "plain-out")
    if sys.platform == "darwin":
        require(plain_target == "aarch64", plain_target)
    require(build_target(dev, root / "dev-out") == plain_target, "dev-out: unexpected default target")
    require(not calls.exists(), "build used a test-only link declaration")
    artifact = root / "linked-out"
    actual = build_target(linked, artifact)
    require(actual == "native", actual)
    subprocess.run([artifact], cwd=linked, env=settings, check=True, timeout=30)
    run("run", cwd=linked)
    run("run", "-t", "native", cwd=linked)
    own = member(
        "own", '[link]\nc_sources = ["support.c"]\n',
        'extern "qq_default_answer" c_answer() i32\nmain() int uses mem: if c_answer()==17: 0 else: 1\n',
    )
    own.rename(root / "own")
    own = root / "own"
    (own / "support.c").write_bytes((bridge / "support.c").read_bytes())
    run("run", cwd=own)
    if sys.platform == "darwin":
        for flags in (["-g", "-t", "native"], ["-g"], ["--profile"]):
            run("run", *flags, cwd=own)
            if any(temp.glob("qq_run*")):
                raise AssertionError((flags, list(temp.iterdir())))
    for target in ([], ["-t", "native"]):
        tests = json.loads(run("test", *target, "--diff", "--json", "src/main.qq", cwd=linked).stdout)
        require(tests["passed"] == 1 and tests["cases"][0]["name"] == "linked", tests)
    if plain_target == "aarch64":
        (root / "cli.qq").write_text(
            'extern "sqlite3_libversion_number" version() i32\ntest "cli library": assert(version()>0)\n'
        )
        run("test", "-t", "native", "--diff", "-l", "sqlite3", "cli.qq", cwd=root)
        direct_before = calls.read_text()
        loose = member("loose", "[deps]\n" + dep, "main():\n _=0\n")
        loose.rename(root / "loose")
        require(build_target(root / "loose", root / "loose-out") == "aarch64", "loose-out: unexpected default target")
        (plain / "include").mkdir()
        plain_manifest = plain / "qq.toml"
        plain_manifest.write_text('name = "plain"\n[link]\ninclude_dirs = ["include"]\n')
        (plain / "include" / "nested.h").symlink_to(bridge / "support.c")
        require(build_target(plain, root / "include-out") == "aarch64", "include-out: unexpected default target")
        rejected = run("build", "-t", "native", "-o", str(root / "unsafe-out"), cwd=plain, code=1)
        require("symlink:" in rejected.stderr, rejected.stderr)
        (plain / "include" / "nested.h").unlink()
        plain_manifest.write_text('name = "plain"\n[deps]\nmissing = { path = "../../absent" }\n')
        require((ws / "qq.lock").is_file(), "missing workspace lock")
        require(build_target(plain, root / "stale-out") == "aarch64", "stale-out: unexpected default target")
        (linked / "src/pure.qq").write_text("main():\n _=0\n")
        run("build", "-t", "aarch64", "-o", str(root / "direct-out"), "src/pure.qq", cwd=linked)
        bad = run("build", "--verify-output", "-o", str(root / "incompatible"), cwd=linked, code=2)
        require("--verify-output cannot use package C link inputs" in bad.stderr, bad.stderr)
        require(not (root / "incompatible").exists(), "incompatible build wrote an artifact")
        require(calls.read_text() == direct_before, "the direct target invoked pkg-config")

    before = calls.read_text()
    skipped = json.loads(run("test", "--json", "-k", "absent", "src/dev_test.qq", cwd=dev).stdout)
    require(skipped["total"] == 0 and calls.read_text() == before, skipped)
    tests = json.loads(run("test", "--json", "src/dev_test.qq", cwd=dev).stdout)
    require(tests["passed"] == 1 and tests["cases"][0]["name"] == "dev link", tests)
    require(calls.read_text() != before, "test did not process its link declaration")
    if sys.platform == "darwin" or plain_target == "native":
        before = calls.read_text()
        tests = json.loads(run("test", "--workspace", "--json").stdout)
        require({c["name"] for c in tests["cases"] if c["ok"]} == {"linked", "dev link", "plain"}, tests)
        require(set(calls.read_text()[len(before):].splitlines()) == {
            "--libs qq-default-bridge", "--libs qq-default-devbridge",
        }, "unexpected workspace link flags")
        require((ws / "qq.lock").read_bytes() == lock, "workspace test rewrote the shared lock")
    bench = json.loads(run("bench", "--json", "--warmup", "0", "--runs", "1", "src/main.qq", cwd=linked).stdout)
    require(bench["ok"] and bench["target"] == "native", bench)


if __name__ == "__main__":
    repo = Path(__file__).resolve().parents[1]
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=repo / "bin/qq")
    parser.add_argument("--std", type=Path, default=repo / "std")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-default-link-") as folder:
        check(args.qq.resolve(), Path(folder).resolve(), args.std.resolve())
    print("Default build, run, test and benchmark link targets passed")
