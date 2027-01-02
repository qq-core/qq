"""Check the streams, ownership and completion of POSIX debugger processes."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import signal
import subprocess
import tempfile

from direct_host import build_verified, direct_runner
from seed_fixture import seed_copy

ROOT = Path(__file__).resolve().parents[1]

CHILD = r"""
#include <signal.h>
#include <string.h>
#include <unistd.h>

int main(int argc, char **argv) {
    if (argc != 6 || strcmp(argv[0], "distinct argv zero") ||
        strcmp(argv[1], "a b '$*") || argv[2][0] || strcmp(argv[3], "λ") ||
        access("child.tag", F_OK) != 0) return 11;
    void (*previous)(int) = signal(SIGPIPE, SIG_IGN);
    if (previous != (!strcmp(argv[5], "ignore") ? SIG_IGN : SIG_DFL)) return 15;
    char c;
    if (read(0, &c, 1) != 1 || c != 26 || read(0, &c, 1) != 0) return 12;
    if (write(1, "A\0B", 3) != 3 || write(2, "C\n", 2) != 2) return 13;
    if (!strcmp(argv[4], "aux") && write(3, "16", 2) != 2) return 14;
    return 127;
}
"""

PARENT = r'''import std/_child_proc as child

rejected(exe,cwd str) bool uses alloc io sync:
 p,input,out,err=child.start(exe,["failed"],cwd) !io {return true} !unavailable {return false}
 input.close()
 out.close()
 err.close()
 _=p.wait(5000) !_: none
 p.close()
 false

probe(exe,cwd str,aux,stop bool) int uses io alloc sync:
 mode=if aux: "aux" else: "plain"
 args=["distinct argv zero","a b '$*","","λ",mode,arg(4)]
 p,input,out,err=child.start(exe,args,cwd,aux) !unavailable {return 21} !io {return 22}
 defer p.close()
 defer out.close()
 defer err.close()
 if input.descriptor()<0||out.descriptor()<0||err.descriptor()<0 {input.close();return 23}
 for ms in [0,2]:
  first=p.wait(ms) !_ {input.close();return 24}
  if first!=none {input.close();return 25}
 if stop:
  p.terminate(37) !_ {input.close();return 26}
 else:
  b byte[1]=[26]
  n=input.write(b[..]) !_ {input.close();return 27}
  if n!=1 {input.close();return 28}
 input.close()
 status=p.wait(5000) !_ {return 30}
 if status==none||(status??0)!=(if stop: 137 else: 127): return 31
 again=p.wait(0) !_ {return 32}
 if again!=status: return 33
 if stop: return 0
 a byte[8]
 got=out.read_into(a[..]) !_ {return 34}
 if got!=(if aux: 5 else: 3)||a[0]!=65||a[1]!=0||a[2]!=66: return 35
 if aux&&(a[3]!=67||a[4]!=10): return 36
 got=out.read_into(a[..]) !_ {return 37}
 if got!=0: return 38
 got=err.read_into(a[..]) !_ {return 39}
 if got!=2: return 40
 if aux:
  if a[0]!=49||a[1]!=54: return 41
 elif a[0]!=67||a[1]!=10: return 42
 got=err.read_into(a[..]) !_ {return 43}
 if got!=0: return 44
 0

main() int uses io alloc sync:
 exe=arg(1)
 cwd=arg(2)
 for _..12:
  if !rejected(arg(3),cwd)||!rejected(exe,arg(3)): return 45
 for aux in [false,true]:
  for stop in [false,true]:
   rc=probe(exe,cwd,aux,stop)
   if rc!=0: return rc
 0
'''


def bounded_fds(close_standard):
    import resource
    limit, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    resource.setrlimit(resource.RLIMIT_NOFILE, (min(24, limit), hard))
    signal.signal(signal.SIGPIPE, signal.SIG_IGN if close_standard else signal.SIG_DFL)
    if close_standard:
        for fd in range(3):
            os.close(fd)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    if os.name != "posix":
        return
    cc = shutil.which("cc") or shutil.which("clang")
    with tempfile.TemporaryDirectory(prefix="qq_child_") as tmp:
        work = Path(tmp).resolve()
        settings = dict(os.environ, QQ_STD=str(args.std.resolve()), QQ_NO_CACHE="1")
        cwd = work / "working dir"
        cwd.mkdir()
        (cwd / "child.tag").touch()
        exe = work / "child process"
        parent = work / "parent"
        source = work / "parent.qq"
        source.write_text(PARENT, encoding="utf-8")
        (work / "child.c").write_text(CHILD, encoding="utf-8")

        def run(cmd, setup=None):
            p = subprocess.run(cmd, cwd=work, stdin=subprocess.DEVNULL, env=settings,
                               capture_output=True, timeout=60, preexec_fn=setup)
            if p.returncode or (setup and (p.stdout or p.stderr)):
                raise AssertionError((cmd, p.returncode, p.stdout, p.stderr))

        run([cc, "-std=c11", "child.c", "-o", exe])
        builds = [(args.qq.resolve(), "c11", ())]
        if args.qqc:
            builds.append((seed_copy(work, args.qqc.resolve()), "c11", ()))
        if platform.system() == "Linux":
            for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
                builds.append((args.qq.resolve(), target, direct_runner(target, ROOT, test_driver=True)))
        for compiler, target, runner in builds:
            for mode in ("-O0", "--release"):
                if target == "c11":
                    output = work / "parent.c"
                    run([compiler, "build", mode, "-t", target, source, "-o", output])
                    run([cc, "-std=c11", "-O2", output, "-o", parent, "-lm", "-pthread"])
                else:
                    build_verified(compiler, target, source, parent, mode, cwd=work, env=settings)
                if runner is None:
                    print(f"BUILD ONLY {target} {mode}, no native or QEMU runner")
                    continue
                for closed in (False, True):
                    run([*runner, parent, exe, cwd, work / "absent", "ignore" if closed else "default"],
                        lambda: bounded_fds(closed))
                print(f"PASS {compiler.name} {target} {mode} argv, cwd, streams, wait and cleanup")


if __name__ == "__main__":
    main()
