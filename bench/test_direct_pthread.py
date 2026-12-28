#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise hosted Linux workers with libc TLS and pthread cleanup."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import sys
import tempfile

from direct_host import direct_runner
from test_direct_elf_image import LOADERS

ROOT = Path(__file__).resolve().parents[1]
TARGETS = ("aarch64-linux",)
PLAIN = '''\
extern "__errno_location" errno_slot() *i32 uses mem
extern "close" close_bad(fd i32) i32 uses io mem

worker(raw uint) uses io mem:
 done=raw as *bool
 *done=close_bad(-1)==-1&&*errno_slot()==9

main() uses io sync mem panic:
 assert(thread_join(0)==-1&&thread_spawn(0,0)==0)
 done=false
 h=thread_spawn(worker,(&done) as uint)
 assert(h!=0&&thread_join(h)==0&&done)
 puts("joined")
'''

SIGNALS = '''\
struct Stack: sp uint,flags,pad i32,size uint
struct Job: key word,done bool,parent *i32,stack *uint

extern "__errno_location" errno_slot() *i32 uses mem
extern sigaltstack(stack,old *Stack) i32 uses mem
extern pthread_key_create(key *word,finish fn(*Job)) i32 uses mem
extern pthread_setspecific(key word,value *Job) i32 uses mem
extern pthread_key_delete(key word) i32 uses mem
extern "raise" send_signal(sig i32) i32 uses io mem

alt_stack() uint uses mem panic:
 ss=Stack{}
 assert(sigaltstack(0 as *Stack,&ss)==0&&ss.flags==0&&ss.size==128*1024)
 ss.sp

// The worker's stack must still handle signals during pthread cleanup.
finish(job *Job) uses io mem panic:
 assert(*errno_slot()==217&&alt_stack()==*job.stack)
 assert(send_signal(15)==0)
 job.done=true

worker(raw uint) uses alloc mem panic:
 job=raw as *Job
 job.stack=alloc(8) as *uint
 *job.stack=alt_stack()
 slot=errno_slot()
 assert(slot!=job.parent&&pthread_setspecific(job.key,job)==0)
 *slot=217

main() uses io alloc sync mem panic:
 assert(signal_install()!=0)
 job=Job{parent=errno_slot()}
 assert(pthread_key_create(&job.key,finish)==0)
 h=thread_spawn(worker,(&job) as uint)
 assert(h!=0&&thread_join(h)==0)
 assert(job.done&&*job.stack!=alt_stack()&&signal_take()==15)
 free(job.stack as *byte)
 assert(pthread_key_delete(job.key)==0)
 puts("joined")
'''


def runner_for(target, sysroot):
    runner = direct_runner(target, ROOT, test_driver=True)
    loader = LOADERS[target].lstrip("/")
    if runner is not None and not ((sysroot if runner else Path("/")) / loader).is_file():
        return None
    return (*runner, "-L", sysroot) if runner else runner


def exercise(qq, target, runner, work):
    work.mkdir()
    empty = work / "empty"
    empty.mkdir()
    settings = {"PATH": str(empty), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    for case, text in (("plain", PLAIN), ("signals", SIGNALS)):
        source = work / (case + ".qq")
        source.write_text(text, encoding="utf-8")
        for index, flags in enumerate(((), ("--release",), ("-g",), ("--release", "-g"))):
            exe = work / f"{case}{index}"
            proof = exe.with_suffix(".json")
            command = [qq, "build", "-t", target, *flags, "--verify-output", "--receipt", proof, "-o", exe, source]
            subprocess.run(command, cwd=work, env=settings, check=True, timeout=45)
            receipt = json.loads(proof.read_bytes())
            data = exe.read_bytes()
            assert receipt["backend_verified"] and receipt["target"] == target, receipt
            assert receipt["release"] == ("--release" in flags) and receipt["artifact_bytes"] == len(data), receipt
            assert receipt["artifact_sha256"] == sha256(data).hexdigest(), receipt
            for symbol in (b"libpthread.so.0", b"pthread_create", b"pthread_join"):
                assert symbol + b"\0" in data, (target, case, flags, symbol)
            if runner is not None:
                run = subprocess.run([*runner, exe], cwd=work, env=settings, capture_output=True, timeout=15)
                assert (run.returncode, run.stdout, run.stderr) == (0, b"joined\n", b""), (target, case, flags, run)
    if runner is None:
        print(f"PASS {target} pthread imports and receipts, SKIP execution without a glibc runner")
    else:
        print(f"PASS {target} worker TLS, errors, signal stack and pthread cleanup in all four modes")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=LOADERS, action="append")
    parser.add_argument("--require-emu", action="store_true", help="require execution on every selected target")
    for target in LOADERS:
        parser.add_argument(f"--{target.split('-')[0]}-sysroot", type=Path, default=Path(f"/usr/{target}-gnu"))
    args = parser.parse_args()
    if sys.platform != "linux":
        if args.require_emu:
            parser.error("hosted pthread execution requires Linux")
        print("SKIP hosted pthread regression requires Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq-direct-pthread-") as directory:
        for target in dict.fromkeys(args.target or TARGETS):
            sysroot = getattr(args, target.split("-")[0] + "_sysroot")
            runner = runner_for(target, sysroot.resolve())
            if runner is None and args.require_emu:
                parser.error(f"{target} needs a native glibc loader or QEMU with a glibc sysroot")
            exercise(args.qq.resolve(), target, runner, Path(directory) / target)


if __name__ == "__main__":
    main()
