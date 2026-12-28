#!/usr/bin/env python3
"""Exercise the POSIX installer, the installed compiler and checked release updates offline."""

from __future__ import annotations

import hashlib
import io
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
INSTALL_SH = ROOT / "scripts" / "install.sh"

SANDBOX = tempfile.TemporaryDirectory(prefix="qq_install_")
PREFIX = Path(SANDBOX.name) / "install directory"
WORK = Path(SANDBOX.name) / "work"
FAKE_HOME = Path(SANDBOX.name) / "home"
NON_QQ_DIR = Path(SANDBOX.name) / "unrelated"
DEBUG_FORMATTERS = ("qq_debug.py", "qq_lldb.py", "qq_gdb.py")


def run(
    cmd: list[str],
    *,
    cwd: Path,
    env: dict[str, str],
    expect_rc: int = 0,
    timeout: float = 30.0,
) -> subprocess.CompletedProcess[str]:
    p = subprocess.run(cmd, cwd=cwd, env=env, capture_output=True, text=True, timeout=timeout)
    if p.returncode != expect_rc:
        raise AssertionError(
            f"command {cmd!r} in {cwd} exited with rc={p.returncode} (expected {expect_rc})\n"
            f"stdout:\n{p.stdout}\nstderr:\n{p.stderr}"
        )
    return p


def base_env(*, with_path_prefix: bool = False) -> dict[str, str]:
    env = dict(os.environ)
    env.pop("QQ_STD", None)
    env["HOME"] = str(FAKE_HOME)
    env["SHELL"] = "/bin/zsh"
    env.pop("ZDOTDIR", None)
    if with_path_prefix:
        env["PATH"] = f"{PREFIX / 'bin'}:{env.get('PATH', '/usr/bin:/bin')}"
    return env


def check_source_build() -> None:
    src = WORK / "source checkout"
    for d in ("scripts", "selfhost", "target/release", "bin"):
        (src / d).mkdir(parents=True)
    installer = src / "scripts/install.sh"
    shutil.copy2(INSTALL_SH, installer)
    cargo = src / "scripts/cargo"
    cargo.write_text("""#!/bin/sh
set -e
test "$*" = "build --release --bin qqc --target-dir target"
echo fresh > target/release/qqc
""")
    cargo.chmod(0o755)
    # Stop at bootstrap so the fixture never builds or installs a compiler.
    (src / "selfhost/bootstrap.sh").write_text("""set -e
test "$1" = --install
cat "${QQC0:-$SRC/target/release/qqc}"
exit 37
""")
    env = dict(base_env(), SRC=str(src), CARGO_TARGET_DIR=str(WORK / "elsewhere"))
    env.pop("QQC0", None)
    env["PATH"] = f"{cargo.parent}:{env['PATH']}"
    cmd = ["sh", str(installer), "--quiet", "--prefix", str(WORK / "prefix")]
    if run(cmd, cwd=WORK, env=env, expect_rc=37).stdout != "fresh\n":
        raise AssertionError("the initial source build did not use the freshly built seed")
    (src / "bin/qq").touch(mode=0o755)
    seed = src / "target/release/qqc"
    seed.write_text("stale")
    seed.chmod(0o755)
    cmd.append("--from-source")
    if run(cmd, cwd=WORK, env=env, expect_rc=37).stdout != "fresh\n":
        raise AssertionError("the forced source build reused the stale seed")
    cargo.write_text("#!/bin/sh\nexit 1\n")
    run(cmd, cwd=WORK, env=env, expect_rc=1)
    (WORK / "custom seed").write_text("custom")
    env["QQC0"] = "./custom seed"
    if run(cmd, cwd=WORK, env=env, expect_rc=37).stdout != "custom":
        raise AssertionError("the source build ignored the explicit seed")


def check_debug_formatters(sdk: Path) -> None:
    printers = sdk / "share/qq/debug"
    if not printers.is_dir():
        raise AssertionError(printers)
    if {file.name for file in printers.iterdir()} != set(DEBUG_FORMATTERS):
        raise AssertionError(printers)
    for name in DEBUG_FORMATTERS:
        if (printers / name).read_bytes() != (ROOT / "editors/vscode" / name).read_bytes():
            raise AssertionError(name)


def check_unicode_license(sdk: Path) -> None:
    path = Path("std/UNICODE-LICENSE.txt")
    bundled = sdk / path
    if not bundled.is_file() or bundled.read_bytes() != (ROOT / path).read_bytes():
        raise AssertionError(f"the SDK at {sdk} is missing the exact Unicode license")


def check_update(version: str, env: dict[str, str]) -> Path:
    target = {("Darwin", "arm64"): "aarch64-macos", ("Linux", "x86_64"): "x86_64-linux",
              ("Linux", "aarch64"): "aarch64-linux"}[(platform.system(), platform.machine())]
    tag = "v" + version
    run([sys.executable, str(ROOT / "scripts/package.py"), tag, target, str(ROOT / "bin/qq")],
        cwd=WORK, env=env)
    archive = WORK / f"dist/qq-{tag}-{target}.tar.gz"
    archive_copy = WORK / f"qq-{tag}-{target}.norm.tar.gz"
    shutil.copy2(archive, archive_copy)
    sums = archive.parent / "SHA256SUMS.txt"
    # Use the actual release archive and installed dispatcher. Only the transport is local.
    stub = WORK / "curl"
    stub.write_text("""#!/bin/sh
set -eu
while [ "$1" != -o ]; do shift; done
case "$3" in
  https://github.com/qq-core/qq/releases/latest/download/SHA256SUMS.txt|\
  https://github.com/qq-core/qq/releases/download/"$TAG"/*) cp "$DIST/${3##*/}" "$2" ;;
  *) exit 1 ;;
esac
""")
    stub.chmod(0o755)
    offline = dict(env, DIST=str(archive.parent), TAG=tag, PATH=f"{WORK}:{env['PATH']}")

    def update(*args, rc=0):
        return json.loads(run(["qq", "update", *args, "--json"], cwd=WORK, env=offline, expect_rc=rc).stdout)

    old = (PREFIX / "current").resolve(strict=True)
    # A healthy QQ_STD must not hide an incompatible library in the staged SDK.
    shutil.unpack_archive(archive, WORK)
    bundle = WORK / f"qq-{tag}-{target}"
    check_debug_formatters(bundle)
    check_unicode_license(bundle)
    for doc in (*bundle.glob("*.md"), *bundle.glob("*.txt")):
        for rel in re.findall(r"\]\(([^#):\s]+)(?=[#)])", doc.read_text(encoding="utf-8")):
            if not (bundle / rel).exists():
                raise AssertionError(f"{doc.name} links outside the archive: {rel}")
    (bundle / "std/_sdk.qq").write_text('const _SDK_VERSION str = "0.0.0"\n')
    failed = run(["sh", str(bundle / "scripts/install.sh"), "--prefix", str(PREFIX), "--json"],
                 cwd=WORK, env=dict(env, QQ_STD=str(ROOT / "std")), expect_rc=1)
    if not (not json.loads(failed.stdout)["ok"] and "incompatible stdlib" in failed.stderr):
        raise AssertionError(failed)
    if (PREFIX / "current").resolve(strict=True) != old:
        raise AssertionError("the incompatible SDK changed the active release")
    shutil.copyfile(ROOT / "std/_sdk.qq", bundle / "std/_sdk.qq")

    bundle_installer = ["sh", str(bundle / "scripts/install.sh"), "--prefix"]
    printers = bundle / "share/qq/debug"
    (printers / "qq_debug.py").unlink()
    failed = run([*bundle_installer, str(PREFIX)], cwd=WORK, env=env, expect_rc=1)
    if "invalid formatter" not in failed.stderr:
        raise AssertionError(failed)
    if (PREFIX / "current").resolve(strict=True) != old:
        raise AssertionError("the incomplete formatter bundle changed the active release")
    shutil.rmtree(printers)
    legacy = WORK / "legacy SDK"
    run([*bundle_installer, str(legacy)], cwd=WORK, env=env)
    if (legacy / "current/share/qq/debug").exists():
        raise AssertionError("the legacy updater unexpectedly installed the debug formatters")

    sums.write_text(f"{'0' * 64}  {archive.name}\n")
    if update(rc=1)["ok"] is not False:
        raise AssertionError("the legacy updater accepted an incompatible SDK")
    if (PREFIX / "current").resolve(strict=True) != old:
        raise AssertionError("the legacy update failure changed the active release")
    digest = hashlib.sha256(archive.read_bytes()).hexdigest()
    sums.write_text(f"{digest}  {archive.name}\n")
    if update("--check") != dict(ok=True, version=version, available=version, changed=False):
        raise AssertionError("update --check reported an inaccurate release state")
    if (PREFIX / "current").resolve(strict=True) != old:
        raise AssertionError("update --check changed the active release")
    if update("--version", version) != dict(ok=True, version=version, changed=True):
        raise AssertionError("the explicit release update did not install the requested version")
    if not (not old.exists() and not (PREFIX / "bin/qq-a64").exists()):
        raise AssertionError("the update left the old release or its launcher behind")
    current = (PREFIX / "current").resolve(strict=True)
    check_debug_formatters(current)
    check_unicode_license(current)

    def restage(marker: str) -> None:
        nonlocal current
        (current / ".qq-installed").write_text(f"{marker}\n")
        status = update("--check")
        if status != dict(ok=True, version=version, available=version, changed=False):
            raise AssertionError(status)
        if (PREFIX / "current").resolve(strict=True) != current:
            raise AssertionError("update --check changed the current release")
        result = update()
        if result != dict(ok=True, version=version, changed=True) or current.exists():
            raise AssertionError(result)
        current = (PREFIX / "current").resolve(strict=True)
        check_debug_formatters(current)

    # An older updater skipped share/ and saved the bare checksum.
    shutil.rmtree(current / "share")
    restage(digest)
    if platform.system() == "Darwin":
        # The previous updater left a shell launcher and a layout 2 marker.
        launcher = current / "bin/qq"
        launcher.unlink()
        launcher.write_text('#!/bin/sh\nexec "${0%/*}/../libexec/qq" "$@"\n')
        launcher.chmod(0o755)
        restage(f"2:{digest}")
        launcher = current / "bin/qq"
        if not launcher.is_symlink() or launcher.readlink() != Path("../libexec/qq"):
            raise AssertionError(launcher)
    layout = 3 if platform.system() == "Darwin" else 2
    marker = (current / ".qq-installed").read_text()
    if marker != f"{layout}:{digest}\n":
        raise AssertionError(marker)
    archive.unlink()
    if update() != dict(ok=True, version=version, changed=False):
        raise AssertionError("an update without the archive did not recognize the installed release")
    return archive_copy


def check_security_hardening(version: str, env: dict[str, str], norm_arc: Path) -> None:
    target = {("Darwin", "arm64"): "aarch64-macos", ("Linux", "x86_64"): "x86_64-linux",
              ("Linux", "aarch64"): "aarch64-linux"}[(platform.system(), platform.machine())]
    tag = "v" + version
    top = f"qq-{tag}-{target}"
    # 1. Verify package.py produces normalized archives (uid/gid/mtime=0, no symlinks/setuid, single root).
    with tarfile.open(norm_arc, "r:gz") as tf:
        members = tf.getmembers()
        if not members:
            raise AssertionError("empty release archive")
        for m in members:
            if not (m.uid == 0 and m.gid == 0 and m.mtime == 0):
                raise AssertionError(m.name)
            if not (m.isfile() or m.isdir()):
                raise AssertionError(m.name)
            if m.mode & 0o7000 != 0:
                raise AssertionError(oct(m.mode))
            if not (m.name == top or m.name.startswith(top + "/")):
                raise AssertionError(m.name)
    # 2. Reject unsafe --prefix values: colon/tilde injection, relative colon, symlink with trailing slash.
    symlink_prefix = WORK / "sym_prefix"
    real_dir = WORK / "sym_target"
    real_dir.mkdir()
    symlink_prefix.symlink_to(real_dir)
    for bad_prefix in ["~/a:/tmp/evil:b", "rel:path", f"{symlink_prefix}/", f"{WORK}/sub/..", "/.qq"]:
        run(["sh", str(INSTALL_SH), "--prefix", bad_prefix], cwd=WORK, env=base_env(), expect_rc=1)
    # 3. Reject hostile release tarballs (symlink, .. traversal, out-of-root current/, setuid bit).
    bad_dist = WORK / "bad_dist"
    bad_dist.mkdir()
    stub = WORK / "curl"
    if not stub.exists():
        raise AssertionError("the offline curl fixture is missing")
    arc_name = f"{top}.tar.gz"
    offline = dict(env, DIST=str(bad_dist), TAG=tag, PATH=f"{WORK}:{env['PATH']}")
    hostile_cases = [
        ("symlink", lambda tf: _add_symlink(tf, f"{top}/bin/evil", "/etc/passwd")),
        ("traversal", lambda tf: _add_file(tf, f"{top}/../escape", b"x")),
        ("outside_root", lambda tf: _add_file(tf, "current/bin/qq", b"x")),
        ("setuid", lambda tf: _add_file(tf, f"{top}/bin/qq", b"x", mode=0o4755)),
    ]
    old = (PREFIX / "current").resolve(strict=True)
    for label, mutate in hostile_cases:
        arc = bad_dist / arc_name
        with tarfile.open(arc, "w:gz") as tf:
            _add_file(tf, f"{top}/bin/qq", b"#!/bin/sh\n", mode=0o755)
            mutate(tf)
        (bad_dist / "SHA256SUMS.txt").write_text(f"{hashlib.sha256(arc.read_bytes()).hexdigest()}  {arc_name}\n")
        res = json.loads(run(["qq", "update", "--version", version, "--json"],
                             cwd=WORK, env=offline, expect_rc=1).stdout)
        if res["ok"] is not False:
            raise AssertionError(label)
        if (PREFIX / "current").resolve(strict=True) != old:
            raise AssertionError(label)
    # 4. ZDOTDIR with '=' and fish profile escaping with backticks/spaces must install & uninstall cleanly.
    zdot = WORK / "zdot=eq"
    zdot.mkdir()
    zrc = zdot / ".zshrc"
    zrc.write_text("export KEEP=1\n")
    zenv = dict(base_env(), SHELL="/bin/zsh", ZDOTDIR=str(zdot))
    run(["sh", str(INSTALL_SH), "--prefix", str(PREFIX), "--modify-path"], cwd=WORK, env=zenv)
    if f'export PATH="{PREFIX}/bin:$PATH"' not in zrc.read_text():
        raise AssertionError(zrc.read_text())
    run(["sh", str(INSTALL_SH), "--prefix", str(PREFIX), "--uninstall", "--modify-path"], cwd=WORK, env=zenv)
    if zrc.read_text() != "export KEEP=1\n":
        raise AssertionError(zrc.read_text())
    fish_cfg = WORK / "fish_xdg"
    fish_prefix = WORK / "fish `id` dir"
    fenv = dict(base_env(), SHELL="/usr/bin/fish", XDG_CONFIG_HOME=str(fish_cfg))
    run(["sh", str(INSTALL_SH), "--prefix", str(fish_prefix), "--modify-path"], cwd=WORK, env=fenv)
    fish_rc = fish_cfg / "fish/conf.d/qq.fish"
    if not (fish_rc.exists() and f'"{fish_prefix}/bin"' in fish_rc.read_text()):
        raise AssertionError(fish_rc)
    run(["sh", str(INSTALL_SH), "--prefix", str(fish_prefix), "--uninstall", "--modify-path"], cwd=WORK, env=fenv)
    if fish_rc.read_text() != "":
        raise AssertionError(fish_rc.read_text())
    if fish_prefix.exists():
        raise AssertionError(fish_prefix)
    # Re-install default PREFIX so caller's final uninstall assertions remain intact.
    run(["sh", str(INSTALL_SH), "--prefix", str(PREFIX), "--modify-path"], cwd=WORK, env=base_env())


def _add_file(tf: tarfile.TarFile, name: str, data: bytes, mode: int = 0o644) -> None:
    ti = tarfile.TarInfo(name)
    ti.size = len(data)
    ti.mode = mode
    tf.addfile(ti, io.BytesIO(data))


def _add_symlink(tf: tarfile.TarFile, name: str, target: str) -> None:
    ti = tarfile.TarInfo(name)
    ti.type = tarfile.SYMTYPE
    ti.linkname = target
    tf.addfile(ti)


def check_macos_launcher(env: dict[str, str]) -> None:
    if platform.system() != "Darwin":
        return
    launcher = PREFIX / "bin/qq"
    libraries = WORK / "loader search"
    libraries.mkdir()
    (libraries / "qq.toml").write_text('name = "probe"\nversion = "0.0.0"\n', encoding="utf-8")
    (libraries / "probe.qq").write_text(
        "import std/math\nmain(): assert(math.sqrt(9.0)==3.0)\n", encoding="utf-8",
    )
    # Use an unrelated argv[0] to check whether this compiler finds its own SDK.
    probe = subprocess.run(
        ["probe", "check", "--no-cache", "probe.qq"], executable=PREFIX / "libexec/qq",
        cwd=libraries, env=env, capture_output=True, text=True, timeout=30,
    )
    direct = (probe.returncode, probe.stderr) == (0, "")
    if not direct and not (probe.returncode == 1 and "std/math" in probe.stderr):
        raise AssertionError(probe)
    if direct:
        valid = launcher.is_symlink() and launcher.readlink() == Path("../libexec/qq")
    else:
        valid = not launcher.is_symlink() and launcher.read_bytes().startswith(b"#!/bin/sh\n")
    if not valid:
        raise AssertionError((launcher, direct))
    source = WORK / "loader.qq"
    expected = json.dumps(str(libraries) if direct else "", ensure_ascii=False)
    source.write_text(
        "import std/os\n\n"
        "_check_loader_path() uses io:\n"
        f' assert(os.env_or("DYLD_LIBRARY_PATH","")=={expected})\n\n'
        "main() uses io: _check_loader_path()\n"
        'test "installed loader path": _check_loader_path()\n',
        encoding="utf-8",
    )
    launch_env = dict(env, DYLD_LIBRARY_PATH=str(libraries))
    run(["qq", "run", "-t", "native", source.name], cwd=WORK, env=launch_env)
    report = run(["qq", "test", "-t", "native", source.name], cwd=WORK, env=launch_env)
    if "1 tests, 1 passed, 0 failed" not in report.stdout:
        raise AssertionError(report)


def check_project(env: dict[str, str]) -> None:
    run(["qq", "init", "app"], cwd=WORK, env=env)
    app = WORK / "app"
    out = app / "app_rel"

    def qq(*args):
        return run(["qq", *args], cwd=app, env=env).stdout.strip()

    qq("check")
    qq("build", "--release", "-o", str(out))
    if run([str(out)], cwd=app, env=env).stdout.strip() != "hi":
        raise AssertionError("the built project did not print its default greeting")
    if run([str(out), "qq"], cwd=app, env=env).stdout.strip() != "qq":
        raise AssertionError("the built project did not use the supplied argument")
    if qq("d", "--affected", "message") != "ok 1":
        raise AssertionError("the installed compiler did not find the affected symbol")

    (app / "src/main.qq").write_text(
        "import std/math\n\n"
        "main() uses io:\n"
        " v = math.sqrt(math.f64_from_bits(0x3ff0_0000_0000_0003))\n"
        " print_u(math.f64_bits(v))\n\n"
        'test "installed std math sqrt":\n'
        " assert(math.f64_bits(math.sqrt(math.f64_from_bits(0x3ff0_0000_0000_0003))) == 0x3ff0_0000_0000_0001)\n"
        " assert(math.sqrt_f32(4.0) == 2.0)\n"
    )
    qq("build", "--release", "-o", str(out))
    if run([str(out)], cwd=app, env=env).stdout.strip() != str(0x3FF0_0000_0000_0001):
        raise AssertionError("the installed compiler produced an incorrect square root")
    report = qq("test")
    if not ("1 passed" in report or "ok 1" in report):
        raise AssertionError(report)
    safety = json.loads(qq("safety", "--json"))
    if not (safety["ok"] and not safety.get("root_unsafe_blocks") and not safety.get("possible_leaks")):
        raise AssertionError(safety)


def main() -> None:
    FAKE_HOME.mkdir()
    WORK.mkdir()
    rc = FAKE_HOME / ".zshrc"
    rc.write_text("export FOO=bar\n")
    env = base_env(with_path_prefix=True)

    def install(*options, dest=PREFIX, rc=0):
        return run(["sh", str(INSTALL_SH), "--prefix", str(dest), *options],
                   cwd=WORK, env=base_env(), expect_rc=rc).stdout

    install("--uninstall", dest="/", rc=1)
    NON_QQ_DIR.mkdir()
    license_file = NON_QQ_DIR / "LICENSE"
    shutil.copyfile(ROOT / "LICENSE", license_file)
    install(dest=NON_QQ_DIR, rc=1)
    install("--uninstall", dest=NON_QQ_DIR, rc=1)
    if (list(NON_QQ_DIR.iterdir()) != [license_file]
            or license_file.read_bytes() != (ROOT / "LICENSE").read_bytes()):
        raise AssertionError("the installer changed the unrelated directory")
    check_source_build()

    # Interrupt activation. The retry below must work in the same prefix.
    fail = WORK / "mv"
    fail.write_text("#!/bin/sh\nexit 73\n")
    fail.chmod(0o755)
    run(["sh", str(INSTALL_SH), "--prefix", str(PREFIX)], cwd=WORK,
        env=dict(env, PATH=f"{WORK}:{env['PATH']}"), expect_rc=73)
    fail.unlink()
    if f'export PATH="{PREFIX}/bin:$PATH"' not in install():
        raise AssertionError("the installer did not print the PATH command")
    if not (list(FAKE_HOME.iterdir()) == [rc] and rc.read_text() == "export FOO=bar\n"):
        raise AssertionError("the installer modified the shell configuration without being asked")
    if (PREFIX / "LICENSE").read_bytes() != (ROOT / "LICENSE").read_bytes():
        raise AssertionError("the installed license differs from the source license")
    check_debug_formatters(PREFIX / "current")
    check_unicode_license(PREFIX / "current")
    if list((PREFIX / "std").rglob(".DS_Store")):
        raise AssertionError("the installed SDK includes Finder metadata")
    if "OK:" not in install("--check"):
        raise AssertionError("the installer could not verify the installed SDK")
    link = WORK / "qq_symlink"
    link.symlink_to(PREFIX / "bin/qq")
    binaries = [str(link), "qq"]
    if (ROOT / "bin/qq-a64").exists():
        binaries.append("qq-a64")
    for binary in binaries:
        result = run([binary, "find", "parse decimal", "--json"], cwd=WORK, env=env)
        if not any(row.get("name") == "Parser.parse_f64" for row in json.loads(result.stdout)):
            raise AssertionError(result.stdout)
    run([sys.executable, str(ROOT / "scripts/sync_guide.py"), "--sdk", str(PREFIX)], cwd=WORK, env=env)
    skill = (PREFIX / "skills/qq/SKILL.md").read_text(encoding="utf-8")
    if "TcpStream.fd int" not in skill:
        raise AssertionError("keep the public Poller descriptor field in the guide")
    snippet = WORK / "skill.qq"
    for block in skill.split("```qq\n")[1:]:
        snippet.write_text(block.split("\n```", 1)[0] + "\n", encoding="utf-8")
        test = run(["qq", "test", "-t", "interp", "--strict-borrows", "--json", snippet.name], cwd=WORK, env=env)
        result = json.loads(test.stdout)
        if not (result["passed"] == result["total"] > 0):
            raise AssertionError(result)
    version = run(["qq", "--version"], cwd=WORK, env=env).stdout.strip().removeprefix("qq ")
    check_macos_launcher(env)
    check_project(env)

    install("--modify-path")
    changed = rc.read_text()
    if f'export PATH="{PREFIX}/bin:$PATH"' not in changed:
        raise AssertionError(changed)
    install("--modify-path")
    if rc.read_text() != changed:
        raise AssertionError("the second PATH setup changed the shell configuration again")
    cache = PREFIX / "pkg"
    cache.mkdir()
    (cache / "keep").write_text("cached")
    norm_arc = check_update(version, env)
    check_security_hardening(version, env, norm_arc)
    install("--uninstall", "--modify-path")
    install("--uninstall")
    if rc.read_text() != "export FOO=bar\n":
        raise AssertionError("the uninstall did not restore the original shell configuration")
    if not (list(PREFIX.iterdir()) == [cache] and (cache / "keep").read_text() == "cached"):
        raise AssertionError("the uninstall changed the package cache")
    shutil.rmtree(cache)
    install()
    install("--uninstall")
    install("--uninstall")
    if PREFIX.exists():
        raise AssertionError("the empty installation prefix remains after uninstall")
    print("PASS: installed SDK, PATH, source builds, package updates, integrity failure and uninstall")


if __name__ == "__main__":
    with SANDBOX:
        main()
