#!/usr/bin/env python3
"""Check XDG cache root selection for checks and direct builds."""

import argparse
import os
from pathlib import Path
import platform
import re
import shutil
import subprocess
import tempfile

from direct_host import strace_can_trace
from test_mod_cache_bundle import ROOT, require, same_stamp_edit


def exercise_check(qq, root):
    root.mkdir(mode=0o700)
    entry = root / "large.qq"
    # Keep the check large enough to exercise default cache selection.
    source = "".join(f"f{i}(x uint) uint:\n n=x\n" + " n+=1\n" * 20 + " n\n" for i in range(240))
    entry.write_text(source + "main() uint: f0(0)\n", encoding="utf-8")
    settings = {"PATH": "", "HOME": str(root), "TMPDIR": str(root), "QQ_STD": str(ROOT / "std")}
    relative = root / "relative-xdg"
    fallback = root / ".cache/qq/check_cache"

    def check(xdg="", disabled=False):
        command = [qq, "check", entry.name]
        if disabled:
            command.insert(2, "--no-cache")
        result = subprocess.run(command, cwd=root, env=settings | {"XDG_CACHE_HOME": xdg},
                                capture_output=True, timeout=30)
        require(result.returncode == 0, result)
        return result.stdout, result.stderr

    cold = check(disabled=True)
    require(check(relative.name) == cold and not relative.exists(), "a relative XDG setting changed check output")
    slots = list(fallback.rglob("*.ok"))
    require(len(slots) == 1, f"expected a check marker at the default cache root: {slots}")
    marker, = slots
    os.utime(marker, ns=(0, 0))
    for xdg in ("", "./" + relative.name):
        require(check(xdg) == cold and marker.stat().st_mtime_ns == 0,
                "relative and unset XDG settings did not reuse the same check marker")
    require(not relative.exists(), "the relative XDG directory was created")
    absolute = root / "absolute-xdg"
    require(check(str(absolute)) == cold and len(list((absolute / "qq/check_cache").rglob("*.ok"))) == 1,
            "an absolute XDG setting did not select the configured check cache")


def image_bytes(trace):
    total = 0
    probed = False
    for line in trace.read_text().splitlines():
        if not line.startswith("read("):
            continue
        read = re.search(r", (\d+)\)\s+= (\d+)$", line)
        require(read, f"unexpected compiler read trace: {line}")
        requested, count = map(int, read.groups())
        # The bootstrap runtime may read one ELF header prefix to identify the host ABI.
        if not probed and requested == count == 20:
            probed = True
        else:
            total += count
    return total


def exercise_bootstrap(qqc, root, entry, settings, tracer, trace, available):
    command = [qqc, "check", entry.name]
    if tracer:
        command = [tracer, "-qq", "-e", "trace=stat,statx,newfstatat", "-o", trace, *command]
    result = subprocess.run(command, cwd=root, env=settings, capture_output=True, timeout=30)
    require((result.returncode, result.stdout, result.stderr) == (0, b"", b""), result)
    if tracer:
        # The bootstrap check uses file metadata to identify the compiler.
        probed = '"/proc/self/exe"' in trace.read_text()
        require(probed == available, f"unexpected bootstrap image lookup with {settings['QQ_CACHE_DIR']}")


def exercise_admission(qq, root, entry, settings, cold, qqc):
    public = root / "public"
    public.mkdir()
    public.chmod(0o755)
    nested = root / "nested"
    nested.mkdir(mode=0o700)
    target = root / "target"
    target.mkdir(mode=0o700)
    (nested / "v2").symlink_to(target, target_is_directory=True)
    fallback = root / "unused-xdg"
    valid = root / "private"
    out = root / "probe"
    trace = root / "reads"
    tracer = shutil.which("strace", path="/usr/bin:/bin")
    if tracer and not strace_can_trace(tracer):
        tracer = None
    # A tiny default check skips the compiler read. A release build
    # and an explicitly selected private cache still use the full image.
    for cache in (None, valid, public, nested, "relative", root / "missing/../private"):
        options = settings | {"XDG_CACHE_HOME": str(fallback)}
        commands = [["check"]]
        if cache is not None:
            options["QQ_CACHE_DIR"] = str(cache)
            commands.append(["build", "--release", "-t", "x86_64-linux", "-o", out])
        for args in commands:
            out.unlink(missing_ok=True)
            command = [qq, *args, entry.name]
            if tracer:
                command = [tracer, "-qq", "-s", "0", "-P", qq, "-e", "trace=read", "-o", trace, *command]
            result = subprocess.run(command, cwd=root, env=options, capture_output=True, timeout=30)
            require((result.returncode, result.stdout, result.stderr) == (0, b"", b""), result)
            if args[0] == "build":
                require(out.read_bytes() == cold, f"cache root changed the executable for {cache}")
            if tracer:
                total = image_bytes(trace)
                expected = qq.stat().st_size if cache == valid else 0
                require(total == expected, f"{args[0]} read {total} compiler bytes with {cache}")
        if cache is not None and qqc:
            exercise_bootstrap(qqc, root, entry, options, tracer, trace, cache == valid)
    require(any((valid / "v2/qq").glob("*.ok")) and any(valid.rglob("*.graph")), "private cache missing")
    require(public.stat().st_mode & 0o777 == 0o755 and not any(public.iterdir()), "public cache modified")
    require((nested / "v2").is_symlink() and not any(target.iterdir()), "linked cache modified")
    for path in (fallback, root / "relative", root / "missing", root / ".cache"):
        require(not path.exists(), f"unexpected cache path created at {path}")


def exercise(qq, root, qqc):
    entry = root / "main.qq"
    core = root / "core.qq"
    out = root / "app"
    entry.write_text("import core\nmain() uint: core.offset()\n", encoding="utf-8")
    core.write_text('offset() uint:\n n=0\n if "on"=="on": n=1\n n\n', encoding="utf-8")
    settings = {"PATH": "", "HOME": str(root), "QQ_STD": str(ROOT / "std")}
    explicit = root / "explicit"
    xdg = root / "xdg"
    xdg_cache = xdg / "qq/check_cache"

    def build(answer, **options):
        out.unlink(missing_ok=True)
        options = settings | options
        result = subprocess.run([qq, "build", "--release", "-t", "x86_64-linux", "-o", out, entry.name],
                                cwd=root, env=options, capture_output=True, timeout=30)
        require((result.returncode, result.stdout, result.stderr) == (0, b"", b""), result)
        app = subprocess.run([out], cwd=root, env=options, capture_output=True, timeout=30)
        require((app.returncode, app.stdout, app.stderr) == (answer, b"", b""), app)
        return out.read_bytes()

    def records(directory, pin=False):
        rows = {}
        for path in directory.rglob("*"):
            if path.suffix in (".graph", ".qmi"):
                if pin:
                    os.utime(path, ns=(0, 0))
                stat = path.stat()
                rows[path.relative_to(directory)] = (stat.st_ino, stat.st_mtime_ns)
        return rows

    cold = build(1, QQ_CACHE_DIR=str(explicit), XDG_CACHE_HOME=str(xdg))
    exercise_admission(qq, root, entry, settings, cold, qqc)
    expected = records(explicit, pin=True)
    require(len(expected) == 3 and sum(path.suffix == ".graph" for path in expected) == 1 and not xdg.exists(),
            "expected QQ_CACHE_DIR to hold the checked graph and both module records")
    require(build(1, XDG_CACHE_HOME=str(xdg)) == cold, "XDG build changed the executable")
    seed = records(xdg_cache, pin=True)
    require(seed.keys() == expected.keys(), "expected a checked graph and two module records in the XDG cache")
    require(build(1, XDG_CACHE_HOME="relative-xdg") == cold, "ignored XDG setting changed the executable")
    home = root / ".cache/qq/check_cache"
    fallback = records(home, pin=True)
    require(not (root / "relative-xdg").exists() and fallback.keys() == expected.keys(),
            "a relative XDG setting should fall back to HOME")
    same_stamp_edit(core, b'"on"=="on"', b'"no"=="on"')
    edited = build(0, XDG_CACHE_HOME=str(xdg))
    require(records(xdg_cache) == seed and records(explicit) == expected,
            "edited build did not replay XDG records in isolation")
    require(build(0, XDG_CACHE_HOME=str(xdg), QQ_NO_CACHE="1") == edited and records(xdg_cache) == seed,
            "uncached build changed the executable or the existing XDG records")
    require(build(0) == edited and records(home) == fallback, "HOME did not reuse the checked records after an edit")
    profile = root / "profile"
    require(build(0, HOME="", USERPROFILE=str(profile)) == edited
            and records(profile / ".cache/qq/check_cache").keys() == expected.keys(),
            "an empty HOME did not fall back to USERPROFILE")
    disabled = root / "disabled-xdg"
    require(build(0, XDG_CACHE_HOME=str(disabled), QQ_NO_CACHE="1") == edited and not disabled.exists(),
            "expected QQ_NO_CACHE to skip XDG records and preserve the result")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path, help="also check cache selection in the bootstrap compiler")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP direct build cache test requires x86-64 Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_build_xdg_") as directory:
        root = Path(directory).resolve()
        exercise_check(args.qq.resolve(), root / "check")
        qqc = args.qqc.resolve() if args.qqc else None
        if qqc:
            exercise_check(qqc, root / "bootstrap-check")
        exercise(args.qq.resolve(), root, qqc)
    print("PASS XDG cache selection for checks and direct builds")


if __name__ == "__main__":
    main()
