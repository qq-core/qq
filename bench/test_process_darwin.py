#!/usr/bin/env python3
"""Compare POSIX launch, capture and interrupted waits on the direct macOS target."""
import argparse
import os
from pathlib import Path
import signal
import subprocess
import tempfile
import time

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = '''import std/io
import std/os
import std/signal

main() int uses io alloc sync:
 mode=arg(1)
 if mode!="pair"&&!signal.install(): return 90
 use args=os.args_all()
 av=args.as_slice()[2..]
 rc=if mode=="capture": 0 as int else: os.exec(av)
 if mode!="exec":
  use out=os.capture(av,0) !exec {io.println(f"{rc} exec");return 0} !_ {return 91}
  if mode=="pair" {io.println(f"{rc} {out.code}");return 0}
  rc=out.code
 pending=signal.take()
 io.println(f"{rc} {pending}")
 0
'''


def interrupted(prefix, mode, work, settings):
    # End capture before blocking. Both calls must wait until the child reads the release line.
    ready = work / "ready"
    ready.unlink(missing_ok=True)
    script = 'exec 1>&- 2>&-; printf R >ready; IFS= read -r x; [ "$x" = GO ] || exit 98; exit 37'
    cmd = [*prefix, mode, "/bin/sh", "-c", script]
    with subprocess.Popen(cmd, cwd=work, env=settings, stdin=subprocess.PIPE,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as p:
        try:
            deadline = time.monotonic() + 5
            while not ready.exists():
                if p.poll() is not None or time.monotonic() >= deadline:
                    raise RuntimeError(f"{cmd} failed to reach waitpid")
                time.sleep(0.01)
            time.sleep(0.03)
            p.send_signal(signal.SIGTERM)
            time.sleep(0.03)
            out, err = p.communicate(b"GO\n", timeout=5)
            if (p.returncode, out, err) != (0, b"37 15\n", b""):
                raise AssertionError((cmd, p.returncode, out, err))
        finally:
            if p.poll() is None:
                p.kill()


def exercise(prefix, work, settings, signals):
    def pair(command, expected, path="/bin:/usr/bin"):
        p = subprocess.run([*prefix, "pair", *command], cwd=work, env=dict(settings, PATH=path),
                           capture_output=True, text=True, timeout=10)
        if (p.returncode, p.stdout, p.stderr) != (0, expected + "\n", ""):
            raise AssertionError((p, expected))

    pair(["/bin/sh", "-c", 'kill -TERM "$$"'], "-1 -15")
    pair(["/bin/sh", "-c", "exit 143"], "143 143")
    # Never interpret an invalid image as shell input or continue to the later copy.
    name = "qq_probe"
    pair(["plain/" + name], "-1 exec", "ok")
    pair([name], "-1 exec", "plain:ok")
    pair(["./" + name], "34 34", "ok")
    pair([name], "32 32", "denied:ok")
    pair([name], "34 34", "missing::ok")
    # A single candidate exactly one byte too long is a terminal launch failure.
    limit = os.pathconf(work, "PC_PATH_MAX")
    pair([name], "-1 exec", "x" * (limit - len(name) - 1) + ":ok")
    if signals:
        for mode in ("exec", "capture"):
            interrupted(prefix, mode, work, settings)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--targets", default="aarch64", help="comma-separated targets, default aarch64 on macOS")
    args = parser.parse_args()
    qq = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(args.std.resolve()))
    with tempfile.TemporaryDirectory() as tmp:
        work = Path(tmp)
        src = work / "proc.qq"
        src.write_text(PROGRAM)
        for directory, code in (("plain", 53), ("ok", 32), ("denied", 33), (".", 34)):
            f = work / directory / "qq_probe"
            f.parent.mkdir(exist_ok=True)
            f.write_text(("" if directory == "plain" else "#!/bin/sh\n") + f"exit {code}\n")
            f.chmod(0o600 if directory == "denied" else 0o700)
        for target in args.targets.split(","):
            if target == "interp":
                # The interpreter has no OS signal handler.
                exercise([qq, "run", "-t", target, "--strict-borrows", src, "--"], work, settings, False)
                print("PASS interp launch and capture")
                continue
            runner = () if target == "native" else direct_runner(target, ROOT)
            if runner is None:
                parser.error(f"no runner for {target}")
            proof = [] if target == "native" else ["--verify-output"]
            for flags in ([], ["--release"]):
                profile = "release" if flags else "dev"
                binary = work / f"{target}-{profile}"
                subprocess.run([qq, "build", "-t", target, *proof, *flags, "-o", binary, src],
                               cwd=work, env=settings, check=True, timeout=60)
                exercise([*runner, binary], work, settings, True)
                print("PASS", target, profile, "launch, capture and interrupted waits")


if __name__ == "__main__":
    main()
