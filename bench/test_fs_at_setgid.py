#!/usr/bin/env python3
"""Regression test ensuring fs.temp_dir_new strips inherited S_ISGID bits across POSIX backends."""
from __future__ import annotations

import argparse
import os
import platform
import shutil
import stat
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

PROG = """\
import std/fs

main() int uses io alloc:
 d = fs.temp_dir_new("sgid-")?
 defer _ = fs.remove_all(d.as_str())
 st = fs.stat(d.as_str())?
 if (st.mode & 0o7777) != 0o700:
  eputs(f"BAD_MODE={st.mode & 0o7777}\\n")
  return 10
 puts(d.as_str())
 0
"""

DIRECT_PRIVATE_CHECK = """\
import std/os

main() int uses io alloc:
 target = os.env("QQ_CHECK_DIR") ?? ""
 if target.len == 0: return 2
 fd = sys_fs_at(-1, 1, target, "")
 if fd < 0: return 3
 defer _ = close_fd(fd as uint)
 if args_len() == 2:
  print_i(sys_fs_at(fd, 11, "child", ""))
  return 0
 if sys_fs_at(fd, 10, "", "") != 0:
  eputs("UNEXPECTED_PRIVATE_DIR_TRUE\\n")
  return 12
 0
"""


def run_cmd(cmd, cwd, env, expect=0):
    p = subprocess.run(
        [str(c) for c in cmd],
        cwd=cwd,
        env=env,
        capture_output=True,
        timeout=60,
    )
    if expect is not None and p.returncode != expect:
        raise AssertionError(
            f"cmd={cmd} rc={p.returncode} expect={expect}\n"
            f"STDOUT:\n{p.stdout.decode('utf-8', 'replace')}\n"
            f"STDERR:\n{p.stderr.decode('utf-8', 'replace')}"
        )
    return p


def verify_exec(cmd, cwd, env_sgid, sgid_dir, label):
    p = run_cmd(cmd, cwd, env_sgid)
    out = p.stdout.decode("utf-8", "replace").strip()
    if not out.startswith(str(sgid_dir)) or any(sgid_dir.iterdir()):
        raise AssertionError((label, out, sgid_dir, list(sgid_dir.iterdir())))


def check_private_mode(cmd, tmp, base, target, trace):
    parent = tmp / target
    child = parent / "child"
    child.mkdir(parents=True)
    settings = dict(base, QQ_CHECK_DIR=parent.name)
    command = [*cmd, "set"]
    child.chmod(0o750)
    ok = run_cmd(command, tmp, settings)
    if ok.stdout != b"0\n" or stat.S_IMODE(child.stat().st_mode) != 0o700:
        raise AssertionError((target, "set private mode", ok))
    if not trace:
        return
    child.chmod(0o750)
    # Only lookup operations may report a missing entry as -1.
    log = parent / "fchmod.trace"
    fault = [trace, "-qq", "-o", log, "-e", "trace=fchmod", "-e", "inject=fchmod:error=EPERM:when=1"]
    err = run_cmd([*fault, *command], tmp, settings)
    calls = log.read_text()
    if "(INJECTED)" not in calls or err.stdout != b"-2\n" or stat.S_IMODE(child.stat().st_mode) != 0o750:
        raise AssertionError((target, "failed private mode", err, calls))


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    ap.add_argument("--qqc", type=Path, default=None, help="Optional Stage 0 qqc binary")
    ap.add_argument("--std", type=Path, default=ROOT / "std")
    args = ap.parse_args()

    if platform.system() != "Linux":
        print("SKIP setgid TMPDIR inheritance check targets Linux")
        return

    qq = args.qq.resolve()
    std = args.std.resolve()
    env_base = dict(os.environ, QQ_STD=str(std))

    with tempfile.TemporaryDirectory(prefix="qq-fs-at-setgid-") as td:
        tmp = Path(td).resolve()
        sgid_dir = tmp / "sgid_tmp"
        sgid_dir.mkdir(mode=0o777)
        os.chmod(sgid_dir, 0o2777)
        if not (stat.S_IMODE(sgid_dir.stat().st_mode) & stat.S_ISGID):
            print("SKIP filesystem did not preserve S_ISGID on test directory")
            return

        # Pre-existing directories with special mode bits must be rejected by op 10.
        special_dirs = []
        for name, mode in (("mode_2700", 0o2700), ("mode_1700", 0o1700), ("mode_4700", 0o4700)):
            d = tmp / name
            d.mkdir(mode=0o700)
            os.chmod(d, mode)
            if stat.S_IMODE(d.stat().st_mode) == mode:
                special_dirs.append(name)

        src = tmp / "check_temp_dir.qq"
        src.write_text(PROG)
        priv_src = tmp / "check_private_dir.qq"
        priv_src.write_text(DIRECT_PRIVATE_CHECK)

        env_sgid = dict(env_base, TMPDIR=str(sgid_dir))

        def run_both(temp_cmd, priv_cmd, label):
            verify_exec(temp_cmd, tmp, env_sgid, sgid_dir, label)
            for name in special_dirs:
                env_chk = dict(env_base, QQ_CHECK_DIR=name)
                run_cmd(priv_cmd, tmp, env_chk)

        # 1. Selfhost interpreter with strict borrows.
        run_both(
            [qq, "run", "-t", "interp", "--strict-borrows", src],
            [qq, "run", "-t", "interp", "--strict-borrows", priv_src],
            "interp",
        )

        # 2. Selfhost native (C11) and direct ISA targets.
        targets = [("native", [])]
        for arch, qemu in (("x86_64", "x86_64"), ("aarch64", "aarch64"), ("riscv64", "riscv64")):
            if platform.machine() == arch:
                targets.append((arch + "-linux", []))
            elif emu := shutil.which("qemu-" + qemu):
                targets.append((arch + "-linux", [emu]))

        trace = shutil.which("strace")
        if trace and run_cmd([trace, "-qq", "-o", os.devnull, "-e", "inject=fchmod:error=EPERM:when=1",
                              "true"], tmp, env_base, expect=None).returncode:
            trace = None
        if not trace:
            print("SKIP fchmod failure injection requires strace support")

        tested = ["interp"]
        for target, prefix in targets:
            t_bin = tmp / f"temp_{target}"
            p_bin = tmp / f"priv_{target}"
            verify_flag = ["--verify-output"] if target.endswith("-linux") else []
            run_cmd([qq, "build", "--release", "-t", target, *verify_flag, "-o", t_bin, src], tmp, env_base)
            run_cmd([qq, "build", "--release", "-t", target, *verify_flag, "-o", p_bin, priv_src], tmp, env_base)
            t_bin.chmod(0o755)
            p_bin.chmod(0o755)
            run_both([*prefix, t_bin], [*prefix, p_bin], target)
            check_private_mode([*prefix, p_bin], tmp, env_base, target, trace)
            tested.append(target)

        # Verify macOS AArch64 direct backend machine code also passes output verification.
        if platform.machine() == "x86_64":
            run_cmd([qq, "build", "--release", "-t", "aarch64", "--verify-output", "-o", tmp / "temp_mac", src], tmp, env_base)

        # 3. Stage 0 qqc (interp + native C11) when provided.
        if args.qqc is not None:
            qqc = args.qqc.resolve()
            run_both(
                [qqc, "run", "-t", "interp", src],
                [qqc, "run", "-t", "interp", priv_src],
                "stage0-interp",
            )
            tested.append("stage0-interp")
            s0_t = tmp / "temp_stage0_native"
            s0_p = tmp / "priv_stage0_native"
            run_cmd([qqc, "build", "--release", "-t", "native", "-o", s0_t, src], tmp, env_base)
            run_cmd([qqc, "build", "--release", "-t", "native", "-o", s0_p, priv_src], tmp, env_base)
            s0_t.chmod(0o755)
            s0_p.chmod(0o755)
            run_both([s0_t], [s0_p], "stage0-native")
            check_private_mode([s0_p], tmp, env_base, "stage0-native", trace)
            tested.append("stage0-native")

    print("PASS test_fs_at_setgid:", ", ".join(tested))


if __name__ == "__main__":
    main()
