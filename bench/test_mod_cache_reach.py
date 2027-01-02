#!/usr/bin/env python3
"""Compare cached reachability with fresh machine-verified Linux builds."""

import argparse
import ctypes
import os
from pathlib import Path
import platform
import select
import shutil
import tempfile

from test_mod_cache_build import Build, change
from test_mod_cache_bundle import ROOT, require


ENTRY = """import helpers
import core
import work
main() uint uses alloc mem io state: helpers.answer(work.advance(os.argc()))+core.offset()
"""
HELPERS = """struct Pair: lo,hi uint
const _TABLE uint[2]=[0,1]
_seed() uint: 2
mut _base uint=_seed()
answer(n uint) uint uses alloc mem state:
 use slots=vec.new<uint>()
 slots.push(n)
 a=Pair{lo=n hi=2}
 b=Pair{lo=1 hi=2}
 if a==b: return slots.len+7+_base+_TABLE[n&1]
 100
"""
CORE = """_left() uint: 2
_right() uint: 5
offset() uint:
 n=_left()
 if "on"=="on": n=n+1
 n
"""


def advance(active):
    helpers = "".join(f"_step{i}(n uint) uint: n^{1 + ((i // 2) % 7)}\n" for i in range(512))
    calls = "".join(f" v=_step{i}(v)\n" for i in range(512)) if active else ""
    return helpers + "advance(n uint) uint:\n v=n\n" + calls + " v\n"


def reference(trial, answer, *flags):
    fresh = trial.build(False, "--verify-output", *flags)
    require(fresh[0][0] == 0 and fresh[2] == (answer, b"", b""), fresh[0::2])
    return fresh


class ReachBuild(Build):
    def build(self, enabled, *flags):
        if enabled:
            # An executable image hit skips the reachability layer this test observes.
            for kind in ("x64image", "x64edit"):
                for image in self.cache.rglob(f"*.{kind}"):
                    image.unlink()
        return super().build(enabled, *flags)


def watched(trial, path, expected, *flags, once=False):
    # Read events also work on mounts which do not update access times.
    libc = ctypes.CDLL(None, use_errno=True)
    fd = libc.inotify_init1(os.O_CLOEXEC)
    if fd < 0:
        raise OSError(ctypes.get_errno(), "inotify_init1")
    try:
        mask = 0x20 | 0x10 if once else 1  # IN_OPEN | IN_CLOSE_NOWRITE or IN_ACCESS
        if libc.inotify_add_watch(fd, os.fsencode(path), mask) < 0:
            raise OSError(ctypes.get_errno(), "inotify_add_watch")
        result = trial.build(True, *flags)
        seen = bool(select.select([fd], [], [], 0)[0])
        require(seen == expected, (path.name, seen, expected))
        if once and seen:
            # Alternating opens and closes stay distinct. File events have no name and take 16 bytes each.
            events = len(os.read(fd, 64)) // 16
            require(events == 2, f'{path.name} expected one open and close, got {events} events')
        return result
    finally:
        os.close(fd)


def replay(trial):
    change(trial.main, ENTRY)
    change(trial.root / "helpers.qq", HELPERS)
    change(trial.core, CORE)
    change(trial.root / "work.qq", advance(active=True))
    fresh = reference(trial, 14)
    require(trial.build(True) == fresh, "cold artifact differs from the verified build")
    records = trial.records(pin=True)
    files = list(trial.cache.rglob("*.xreach"))
    require(len(files) == 1, "cold build did not publish one reachability sidecar")
    sidecar = files[0]
    data = sidecar.read_bytes()
    stamp = sidecar.stat()
    require(watched(trial, sidecar, True) == fresh, "exact replay differs from the verified build")
    require(watched(trial, sidecar, False, "--verify-output") == fresh,
            "verified build differs from the verified reference")

    # The edited function lives in a different module from aggregate lowering and cleanup.
    edited = CORE.replace('"on"=="on"', '"no"=="on"')
    change(trial.core, edited)
    changed = reference(trial, 13)
    require(watched(trial, sidecar, True) == changed, "edited replay differs from the verified build")
    require(trial.records() == records, "edited replay rewrote checked records")
    current = sidecar.stat()
    require((current.st_ino, current.st_mtime_ns) == (stamp.st_ino, stamp.st_mtime_ns),
            "edited replay rewrote the baseline sidecar")

    sidecar.unlink()
    require(trial.build(True) == changed, "missing sidecar changed the edited artifact")
    require(not sidecar.exists() and trial.records() == records, "edited miss published a new baseline")
    truncated = data[:-1]
    sidecar.write_bytes(truncated)
    require(trial.build(True) == changed, "truncated sidecar changed the edited artifact")
    require(sidecar.read_bytes() == truncated and trial.records() == records,
            "edited miss replaced a truncated sidecar")

    change(trial.core, CORE)
    require(trial.build(True) == fresh, "exact repair differs from the verified build")
    require(sidecar.read_bytes() == data and trial.records() == records,
            "exact repair did not restore the original sidecar")

    # A different resolved call must emit the newly reachable function.
    change(trial.core, CORE.replace("n=_left()", "n=_right()"))
    moved = reference(trial, 17)
    require(watched(trial, sidecar, False) == moved, "changed roots differ from the verified build")
    new, = set(trial.cache.rglob("*.xreach")) - {sidecar}
    require(trial.records() != records, "changed call did not refresh the checked generation")
    new_data = new.read_bytes()
    new.write_bytes(data)
    require(trial.build(True) == moved, "sidecar from an older generation changed the artifact")
    require(new.read_bytes() == new_data, "repair did not reproduce the new generation")

    before = set(trial.cache.rglob("*.xreach"))
    unchecked = reference(trial, 17, "--unchecked")
    require(watched(trial, new, False, "--unchecked") == unchecked,
            "unchecked build reused checked reachability")
    unchecked_sidecar, = set(trial.cache.rglob("*.xreach")) - before
    require(watched(trial, unchecked_sidecar, True, "--unchecked") == unchecked,
            "unchecked build did not use its own sidecar")

    compiler = trial.root / "qq-other"
    shutil.copy2(trial.compiler, compiler)
    with compiler.open("ab") as image:
        image.write(b"x")
    trial.compiler = compiler
    require(reference(trial, 17) == moved, "changed compiler image changed the verified artifact")
    before = set(trial.cache.rglob("*.xreach"))
    require(watched(trial, new, False) == moved, "changed compiler image read the old sidecar")
    changed_image, = set(trial.cache.rglob("*.xreach")) - before
    require(watched(trial, changed_image, True) == moved, "changed compiler did not use its own sidecar")

    change(trial.root / "helpers.qq", HELPERS.replace("[0,1]", "[0,2]"))
    constant = reference(trial, 18)
    require(watched(trial, changed_image, False) == constant, "changed constant used the old reachability")


def walk_without_sidecar(trial):
    change(trial.main, "import work\nmain() uint: work.advance(1)\n")
    change(trial.root / "work.qq", advance(active=False))
    require(trial.build(True) == reference(trial, 1), "sparse graph changed the verified artifact")
    require(trial.records() and not list(trial.cache.rglob("*.xreach")),
            "a short walk with many unreachable functions stored a sidecar")


def repair_calls(trial):
    # The helper has no runtime caller. An existing reachability record
    # must not bring the operand of sizeof back into the native call graph.
    source = "helper() uint: 1\nmain() uint:\n v=0\n" + " v+=1\n" * 512 + " sizeof(helper())+v%256\n"
    change(trial.main, source)
    fresh = reference(trial, 8)
    require(trial.build(True) == fresh, "cold build changed a layout query")
    record, = trial.cache.rglob("*.xparts")
    sidecar, = trial.cache.rglob("*.xreach")
    data = record.read_bytes()
    record.unlink()
    require(watched(trial, sidecar, True) == fresh, "repair changed a layout query")
    require(record.read_bytes() == data, "repair changed native call dependencies")


def extern_callbacks(trial):
    # A declaration alone must not switch local function pointers to C adapters.
    program = """plus(x f32) f32: x+1.0
minus(x f32) f32: x-1.0
apply(f fn(f32) f32) f32: f(2.5)
main() int uses io mem sync state:
 n=args_len()
""" + " n+=1\n" * 512 + """ f=if n==513: plus else: minus
 if apply(f)!=3.5: return 91
 0
"""
    change(trial.main, program)
    plain = reference(trial, 0)
    declared = "extern dlsym(handle *byte,name const *byte) *byte uses io mem\n" + program
    live = declared.replace(" n=args_len()", r""" ptr=dlsym(0 as *byte,"atof\0".ptr)
 if ptr==0 as *byte: return 92
 parse=ptr as fn(const *byte) f64
 if parse("3.5\0".ptr)!=3.5: return 93
 n=args_len()""")
    # Only the initializer calls C. Replay must retain both the call and signal flags.
    both = program.replace(" n=args_len()", " if pid<=0||signal_install()==0: return 94\n n=args_len()")
    both += "extern getpid() i32 uses mem\nmut pid i32=trust {getpid()}\n"
    for source in (declared, live, both):
        change(trial.main, source)
        fresh = reference(trial, 0)
        if source == declared:
            require(fresh == plain, "unused extern changed local callback code")
        before = set(trial.cache.rglob("*.xreach"))
        require(trial.build(True) == fresh, "cold callback code differs from verified output")
        sidecar, = set(trial.cache.rglob("*.xreach")) - before
        # Force code generation to use the saved mask even for an unchanged entry.
        for record in trial.cache.rglob("*.xparts"):
            record.unlink()
        require(watched(trial, sidecar, True) == fresh, "cached callback code differs from verified output")


def long_entry(trial):
    from test_signal_linux import interrupt

    # Emission visits the reader before the installer, including on a cache hit.
    program = """pending() int uses io sync: signal_take() as int
main() int uses io net mem sync:
 v=os.argc()
""" + " v=v+1\n" * 512 + """ if v==513: return 1
 if signal_install()==0: return 91
 fds int[1]; events uint[1]; ready uint[1]
 puts("READY")
 _=poll_fds(fds.ptr,events.ptr,ready.ptr,0,-1)
 pending()
"""
    change(trial.main, program)
    fresh = reference(trial, 1)
    require(trial.build(True) == fresh, "long entry changed the verified artifact")
    sidecar, = trial.cache.rglob("*.xreach")
    stamp = sidecar.stat()
    warm = watched(trial, sidecar, True)
    current = sidecar.stat()
    require((current.st_ino, current.st_mtime_ns) == (stamp.st_ino, stamp.st_mtime_ns),
            "warm long entry rewrote its reachability sidecar")
    require(warm[0] == fresh[0] and warm[2] == fresh[2], warm[0::2])
    interrupt([trial.out, "wait"], ready_fd=False)
    require(warm[1] == fresh[1], "warm long entry differs from the verified artifact")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if platform.system() != "Linux" or platform.machine() != "x86_64":
        print("SKIP reachability cache test requires x86-64 Linux")
        return
    with tempfile.TemporaryDirectory(prefix="qq_reach_cache_") as directory:
        root = Path(directory).resolve()
        for case in (replay, walk_without_sidecar, repair_calls, extern_callbacks, long_entry):
            folder = root / case.__name__
            folder.mkdir()
            case(ReachBuild(folder, args.qq.resolve()))
            print(f"PASS reachability {case.__name__}", flush=True)


if __name__ == "__main__":
    main()
