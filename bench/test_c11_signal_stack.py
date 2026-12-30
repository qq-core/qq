"""Check Linux C11 signal stacks and thread startup using native C output."""

import os
from pathlib import Path
import subprocess


ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "bench/fixtures"
PROFILES = {"checked": (), "release": ("--release",), "debug": ("-g",),
            "release-debug": ("--release", "-g")}
CASES = {"normal": b"joined\n", "main": b"0\n1\n", "worker": b"1\n0\n",
         "both": b"0\n0\n", "host": b"1\n1\n", "host-short": b"0\n1\n",
         "small-external": b"small external thread joined\n"}


def run(*args, stdout=b""):
    cmd = tuple(map(str, args))
    proc = subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                          capture_output=True, timeout=120, check=False)
    if (proc.returncode, proc.stdout, proc.stderr) != (0, stdout, b""):
        raise RuntimeError(f"{cmd}: {proc.returncode} {proc.stdout!r} {proc.stderr!r}")


def check_stack(compiler, temp, cc, *, runner=(), profiles=PROFILES):
    for profile in profiles:
        flags = PROFILES[profile]
        generated = temp / "c11_linux_signal_stack.c"
        binary = temp / f"c11_linux_signal_stack-{profile}"
        run(compiler, "build", "-t", "c11", *flags, "-o", generated, FIXTURES / generated.with_suffix(".qq").name)
        run(cc, "-std=c11", "-O2", "-pthread", "-I", temp, "-Wl,--wrap=sigaltstack",
            FIXTURES / "c11_linux_signal_wrap.c", "-lm", "-o", binary)
        for mode, expected in CASES.items():
            run(*runner, binary, mode, stdout=expected)
        print(f"PASS C11 Linux alternate stack and worker lifetime ({profile})", flush=True)
