#!/usr/bin/env python3
"""Cross-target WAL replay, file modes and Linux partial-write recovery regressions."""
from __future__ import annotations

import argparse
import json
import os
import platform
import shutil
import signal
import struct
import subprocess
import tempfile
import zlib
from functools import partial
from pathlib import Path

from direct_host import direct_runner, matches_target, source_facts
from direct_linux import TARGETS, started, wait_ready
from test_sys_stdlib import run
from verify_receipts import check_receipt_schema, unique_fields

ROOT = Path(__file__).resolve().parent.parent
WAL_HEADER = b"QQKV0001"
PARTIAL_LIMIT = 50
STREAM_FRAMES = (
    (b"first", b"abc"),
    (b"exact", b"\xff\x00" * 32_759),
    (b"large", b"\x01\x80\x00" * 21_839 + b"\xfd\x00"),
    (b"last", b"xyz"),
)
MODE_PROG = '''import std/fs
import std/io
import std/kv
import std/str

batch_ok(db const *kv.Db) bool: (db.get("x")??"")=="new"&&(db.get("y")??"absent")==""

streamed_compact(path str) int uses io alloc:
 p=f"{path}.streamed"
 d=kv.open(p.as_str()) !_: return 30
 exact=str.repeat("\\xff\\x00",32759)
 large=str.repeat("\\x01\\x80\\x00",21839)
 large.push("\\xfd\\x00")
 d.put("first","abc") !_: return 31
 d.put("exact",exact.as_str()) !_: return 32
 d.put("gone","discard") !_: return 33
 d.put("large",large.as_str()) !_: return 34
 d.put("last","xyz") !_: return 35
 removed=d.del("gone") !_: return 36
 if !removed: return 37
 d.compact() !_: return 38
 d.put("tail","after") !_: return 39
 d.close()
 r=kv.open_strict(p.as_str()) !_: return 40
 if r.len()!=5||r.stats().recovered_frames!=5: return 41
 if (r.get("exact")??"")!=exact.as_str()||(r.get("large")??"")!=large.as_str(): return 42
 0

limited_compact(path str) int uses io alloc:
 d=kv.open(path) !_: return 43
 failed=false
 d.compact() !io {failed=true} !_: return 44
 if !failed||d.len()!=4||d.stats().dead_bytes!=0: return 45
 io.print("READY\\n")
 gate byte[1]
 _=io.read_stdin_bytes(gate[..]) !_: return 46
 d.put("tail","after") !_: return 47
 io.print("APPENDED\\n")
 _=io.read_stdin_bytes(gate[..]) !_: return 48
 d.compact() !_: return 49
 0

main() int uses io alloc:
 p=arg(1)
 if args_len()>2&&arg(2)=="compact-limit": return limited_compact(p)
 d=kv.open(p) !_: return 11
 d.put("k","v") !_: return 12
 if args_len()>2:
  failed=false
  d.compact() !io {failed=true} !_: return 16
  if !failed: return 17
  return 0
 d.compact() !_: return 13
 if (d.get("k")??"")!="v": return 14
 d.close()
 new_path=f"{p}.new"
 fresh=kv.open(new_path.as_str()) !_: return 15
 dual=f"{p}.dual"
 a=kv.open(dual.as_str()) !_: return 18
 b=kv.open(dual.as_str()) !_: return 19
 a.put("k1","v1") !_: return 20
 b.put("k2","v2") !_: return 21
 a.close()
 b.put_batch(["x","y","x"],["old","","new"]) !_: return 24
 if !batch_ok(&b): return 25
 b.close()
 both=kv.open(dual.as_str()) !_: return 22
 if !both.has("k1")||!both.has("k2"): return 23
 if both.len()!=4||both.stats().recovered_frames!=5||!batch_ok(&both): return 26
 streamed_compact(p)
'''
PARTIAL_PROG = '''import std/io
import std/kv
main() int uses io alloc:
 p=arg(1)
 d=kv.open(p) !_: return 10
 d.put("old","one") !_: return 11
 failed=false
 d.put_batch(["a","b"],["first","second"]) !io {failed=true} !_: return 12
 if !failed: return 13
 if d.has("a")||d.has("b")||!d.has("old"): return 14
 if args_len()>2:
  io.print("READY\\n")
  ch byte[1]
  _=io.read_stdin_bytes(ch[..]) !_: return 17
  failed=false
  d.put("c","third") !io {failed=true} !_: return 18
  if !failed||d.has("c"): return 19
  failed=false
  d.compact() !io {failed=true} !_: return 20
  if !failed: return 21
  return 0
 d.put("x","ok") !_: return 22
 before=d.stats()
 failed=false
 _=d.del("old") !io {failed=true;false} !_ {return 23}
 if !failed||d.get("old")!="one"||d.len()!=2: return 24
 if d.stats().wal_bytes!=before.wal_bytes||d.stats().dead_bytes!=before.dead_bytes: return 25
 d.close()
 reopened=kv.open_strict(p) !_: return 15
 if reopened.has("a")||reopened.has("b")||reopened.get("old")!="one"||reopened.get("x")!="ok": return 16
 return 0
'''
FAIL_TRUNCATE = '''#include <errno.h>
#include <sys/types.h>
int ftruncate(int fd, off_t length) {
 (void)fd;
 (void)length;
 errno=EIO;
 return -1;
}
'''


def prepare_mode(path: Path) -> None:
    path.write_bytes(WAL_HEADER + b"torn-tail")
    if os.name == "posix":
        path.chmod(0o600)


def check_bytes(path: Path, expected: bytes) -> None:
    actual = path.read_bytes()
    if actual != expected:
        raise ValueError(f"{path.name}: expected {expected!r}, got {actual!r}")


def check_mode(path: Path, expected: int) -> None:
    if os.name == "posix":
        mode = path.stat().st_mode & 0o777
        if mode != expected:
            raise ValueError(f"{path.name}: expected mode {expected:o}, got {mode:o}")


def put_frame(key: bytes, value: bytes) -> bytes:
    body = struct.pack("<BII", 1, len(key), len(value)) + key + value
    return body + struct.pack("<I", zlib.crc32(body))


def check_contents(path: Path) -> None:
    # Recovery keeps the last value for x, but the log retains both writes and the empty value between them.
    frames = [(b"k1", b"v1"), (b"k2", b"v2"), (b"x", b"old"), (b"y", b""), (b"x", b"new")]
    expected = {
        "": WAL_HEADER + put_frame(b"k", b"v"),
        ".new": WAL_HEADER,
        ".dual": WAL_HEADER + b"".join(put_frame(k, v) for k, v in frames),
        ".streamed": WAL_HEADER + b"".join(put_frame(k, v) for k, v in (*STREAM_FRAMES, (b"tail", b"after"))),
    }
    for suffix, contents in expected.items():
        check_bytes(path.with_name(path.name + suffix), contents)


def check_recovery(path: Path) -> None:
    check_contents(path)
    check_mode(path, 0o600)
    check_mode(path.with_name(path.name + ".new"), 0o600)


def build(qq: Path, source: Path, target: str, output: Path, tmp: Path, env: dict) -> dict:
    direct = target != "native"
    flags = ["--verify-output"] if direct else []
    cmd = [qq, "build", "--release", "-t", target, *flags, "--receipt", "-", "-o", output, source]
    proof = json.loads(run(cmd, tmp, env).stdout, object_pairs_hook=unique_fields)
    check_receipt_schema(proof, output, target, direct)
    if not proof["release"] or (direct and not matches_target(output.read_bytes(), target)):
        raise ValueError(f"{target}: expected a release build for this target")
    return proof


def check_targets(qq: Path, source: Path, tmp: Path, env: dict) -> None:
    reference = None
    for target in ("native", *TARGETS):
        prefix = () if target == "native" else direct_runner(target, ROOT, test_driver=True)
        if prefix is None:
            continue
        binary = tmp / f"modes_{target}"
        proof = build(qq, source, target, binary, tmp, env)
        reference = source_facts(proof, reference, source, target)
        path = tmp / f"mode_{target}.wal"
        prepare_mode(path)
        run([*prefix, binary, path], tmp, env)
        check_recovery(path)
        if os.name == "posix" and os.geteuid() == 0:
            zero = tmp / f"zero_{target}.wal"
            zero.write_bytes(WAL_HEADER)
            zero.chmod(0)
            run([*prefix, binary, zero, "zero-mode"], tmp, env)
            check_mode(zero, 0)
            check_bytes(zero, WAL_HEADER + put_frame(b"k", b"v"))
        if platform.system() == "Linux" and not prefix:
            check_compact_failure(binary, tmp, env)
        print(f"PASS WAL contents and mode preservation {target}" + (f" via {prefix[0]}" if prefix else ""))
    for target in ("interp", "wasm32"):
        if target == "wasm32" and not shutil.which("node"):
            print("SKIP wasm32 execution requires node")
            continue
        path = tmp / f"mode_{target}.wal"
        prepare_mode(path)
        flags = ["--strict-borrows"] if target == "interp" else ["--release"]
        run([qq, "run", "-t", target, *flags, source, "--", path], tmp, env)
        check_recovery(path)
        print(f"PASS WAL contents and mode preservation {target}")


def check_windows_binary(binary: Path, tmp: Path, env: dict, *, wine: str | None = None) -> None:
    path = tmp / "windows recovery.wal"
    prepare_mode(path)
    command = [binary, path]
    if wine is not None:
        windows_path = "Z:" + str(path).replace("/", "\\")
        command = [wine, binary, windows_path]
    result = run(command, tmp, env)
    if result.stdout or (wine is None and result.stderr):
        raise ValueError(f"unexpected Windows recovery output: {result!r}")
    check_contents(path)


def check_wine(qq: Path, source: Path, tmp: Path, env: dict) -> None:
    wine = shutil.which("wine64")
    if wine is None and Path("/usr/lib/wine/wine64").is_file():
        wine = "/usr/lib/wine/wine64"
    if platform.system() != "Linux" or wine is None:
        print("SKIP Windows execution requires Linux Wine64")
        return
    binary = tmp / "kv_windows.exe"
    build(qq, source, "x86_64-windows", binary, tmp, env)
    wine_env = dict(env, WINEPREFIX=str(tmp / "wineprefix"), WINEARCH="win64", WINEDEBUG="-all")
    try:
        check_windows_binary(binary, tmp, wine_env, wine=wine)
    finally:
        server = Path(wine).with_name("wineserver64")
        if server.is_file():
            run([server, "-k"], tmp, wine_env, expect=None)
    print("PASS Windows recovery, compaction and append preservation via Wine on Linux")


def limited_file_size(limit: int = PARTIAL_LIMIT) -> None:
    import resource
    signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
    _, hard = resource.getrlimit(resource.RLIMIT_FSIZE)
    resource.setrlimit(resource.RLIMIT_FSIZE, (limit, hard))


def check_compact_failure(binary: Path, tmp: Path, env: dict) -> None:
    import resource
    path = tmp / f"compact_limit_{binary.name}.wal"
    original = WAL_HEADER + b"".join(put_frame(k, v) for k, v in STREAM_FRAMES)
    updated = original + put_frame(b"tail", b"after")
    path.write_bytes(original)
    with started([binary, path, "compact-limit"], cwd=tmp, env=env,
                 stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                 preexec_fn=partial(limited_file_size, 96 * 1024)) as proc:
        check_bytes(path, original)
        if list(tmp.glob(".qqkv.*")) or list(tmp.glob(".qq.tmp.*")):
            raise ValueError("partial compaction left a sibling file")
        _, hard = resource.prlimit(proc.pid, resource.RLIMIT_FSIZE)
        resource.prlimit(proc.pid, resource.RLIMIT_FSIZE, (hard, hard))
        proc.stdin.write(b"a")
        proc.stdin.flush()
        wait_ready(proc.stdout, b"APPENDED\n")
        check_bytes(path, updated)
        stdout, stderr = proc.communicate(b"c", timeout=30)
        if proc.returncode:
            raise ValueError(f"failed-compaction child exited {proc.returncode}: {stdout!r} {stderr!r}")
        check_bytes(path, updated)
    print(f"PASS partial compaction preserves the WAL and open handle {binary.name}")


def check_partial_writes(qq: Path, tmp: Path, env: dict) -> None:
    if platform.system() != "Linux":
        print("SKIP fault injection requires Linux RLIMIT_FSIZE and ftruncate preload")
        return
    import resource
    source = tmp / "partial.qq"
    source.write_text(PARTIAL_PROG)
    original = WAL_HEADER + put_frame(b"old", b"one")
    targets = ["native"]
    if platform.machine() == "x86_64":
        targets.append("x86_64-linux")
    for target in targets:
        binary = tmp / f"partial_{target}"
        build(qq, source, target, binary, tmp, env)
        path = tmp / f"partial_{target}.wal"
        result = subprocess.run([binary, path], cwd=tmp, env=env, capture_output=True,
                                timeout=30, preexec_fn=limited_file_size)
        if result.returncode:
            raise ValueError(f"{target}: partial write failed: {result!r}")
        # The second put leaves seven bytes for the 16-byte delete frame.
        check_bytes(path, original + put_frame(b"x", b"ok"))
        print(f"PASS partial batch and delete rollback {target}")
    cc = shutil.which("clang") or shutil.which("cc")
    if not cc:
        raise RuntimeError("clang or cc required for failed-truncate injection")
    c_source = tmp / "fail_truncate.c"
    c_source.write_text(FAIL_TRUNCATE)
    library = tmp / "fail_truncate.so"
    run([cc, "-shared", "-fPIC", "-o", library, c_source], tmp, env)
    path = tmp / "poisoned.wal"
    # The loader splits LD_PRELOAD on spaces and colons. The child starts in the library directory.
    child_env = dict(env, LD_PRELOAD=f"./{library.name}")
    # The first batch frame and a prefix of the second one remain when rollback fails.
    prefix = (original + put_frame(b"a", b"first") + put_frame(b"b", b"second"))[:PARTIAL_LIMIT]
    command = [tmp / "partial_native", path, "poison"]
    with started(command, cwd=tmp, env=child_env, stdin=subprocess.PIPE, stderr=subprocess.PIPE,
                 preexec_fn=limited_file_size) as proc:
        check_bytes(path, prefix)
        _, hard = resource.prlimit(proc.pid, resource.RLIMIT_FSIZE)
        resource.prlimit(proc.pid, resource.RLIMIT_FSIZE, (hard, hard))
        stdout, stderr = proc.communicate(b"continue\n", timeout=30)
        if proc.returncode:
            raise ValueError(f"failed-rollback child exited {proc.returncode}: {stdout!r} {stderr!r}")
        check_bytes(path, prefix)
    print("PASS failed rollback rejects later writes and compaction after lifting the file-size limit")


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    qq = args.qq.resolve()
    std = args.std.resolve()
    env = dict(os.environ, QQ_STD=str(std))
    with tempfile.TemporaryDirectory(prefix="qq_kv_recovery_") as directory:
        tmp = Path(directory).resolve()
        source = tmp / "modes.qq"
        source.write_text(MODE_PROG)
        run([qq, "check", "--dead", source], tmp, env)
        check_targets(qq, source, tmp, env)
        check_wine(qq, source, tmp, env)
        run([qq, "test", "--strict-borrows", "-t", "interp", std / "kv.qq"], tmp, env)
        check_partial_writes(qq, tmp, env)
    print("PASS test_kv_recovery")


if __name__ == "__main__":
    main()
