#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Exercise Win64 staged writes that cross MAX_PATH in the sibling name."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import verified_artifact
from test_win_read_dir_dbcs import windows_runner

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
PAIR = "ソ/ャ"
MIX_IN = "from-extended-01234567890123456789012ャ"
MIX_OUT = "to-extended-0123456789012345678901234ソ"
LIST_DIR = "listing-crossing-max-path-ソ"
PAYLOAD = b"qq\0\xff\r\n"
OLD = b"previous\0bytes"
SOURCE = r'''import std/fs
import std/io
import std/str

const PAYLOAD="qq\x00\xff\r\n"
const MIX_IN=@MIX_IN@
const MIX_OUT=@MIX_OUT@

copy_case(src,dst str) bool uses io:
 fs.copy_file(src,dst) !io: return false
 true

atomic_case(dst str) bool uses io alloc:
 fs.write_atomic(dst,PAYLOAD) !_: return false
 true

discard_case(dst str) bool uses io alloc:
 use file=fs.atomic_file(dst) !_: return false
 file.write_all(PAYLOAD) !write: return false
 true

rename_case(src,dst str) bool uses io:
 fs.rename(src,dst) !io: return false
 true

run(prefix,label str) uses io alloc:
 use src=f"{prefix}source\x83\x83"
 use dst=f"{prefix}copy\x83\x5c"
 use atom=f"{prefix}atomic\x83\x5c"
 use cancelled=f"{prefix}cancel\x83\x5c"
 same=copy_case(src.as_str(),src.as_str())
 copied=copy_case(src.as_str(),dst.as_str())
 written=atomic_case(atom.as_str())
 discarded=discard_case(cancelled.as_str())
 io.println(f"{label} same={same} copy={copied} atomic={written} discard={discarded}")

metadata(path str) bool uses io:
 if !fs.exists(path): return false
 info=fs.stat(path) !io: return false
 info.size==14

directory(path str) bool uses io:
 fs.mkdir_all(path) !io: return false
 if !fs.is_dir(path): return false
 fs.remove_dir(path) !io: return false
 !fs.exists(path)

listing(path str) bool uses io alloc:
 use entries=fs.list_dir(path) !io: return false
 use repeated=str.repeat("\x83\x5c",84)
 use first=f"a{repeated.as_str()}"
 use second=f"b{repeated.as_str()}"
 use third=f"c{repeated.as_str()}"
 seen=0
 for i..entries.len():
  name=entries.name(i)
  kind=entries.kind(i)
  if name=="leaf.txt"&&kind==fs.PK_FILE: seen|=1
  elif name=="\x83\x5c"&&kind==fs.PK_DIR: seen|=2
  elif name==first.as_str()&&kind==fs.PK_FILE: seen|=4
  elif name==second.as_str()&&kind==fs.PK_FILE: seen|=8
  elif name==third.as_str()&&kind==fs.PK_FILE: seen|=16
 entries.len()==5&&seen==31

empty_dir(path str) bool uses io alloc:
 use entries=fs.list_dir(path) !io: return false
 entries.len()==0

reject_dir(path str) bool uses io alloc:
 use entries=fs.list_dir(path) !io: return true
 false

main() uses io alloc:
 run("ordinary\\\x83\x5c\\\x83\x83\\","ordinary")
 run(@SHORT@,"extended-short")
 long=@LONG@
 run(long,"extended-long")
 use incoming=f"{long}{MIX_IN}"
 use outgoing=f"{long}{MIX_OUT}"
 use missing=f"{long}missing\\leaf"
 has_meta=metadata(incoming.as_str())
 into=rename_case("mixed\\.\\source\x83\x83",outgoing.as_str())
 out=rename_case(incoming.as_str(),"mixed\\.\\target\x83\x5c")
 failed=!rename_case("mixed\\spare",missing.as_str())
 use dir=f"{long}directory-crossing-max-path"
 made=directory(dir.as_str())
 io.println(f"mixed into={into} out={out} failed={failed} stat={has_meta} dir={made}")
 use list=f"{long}@LIST_DIR@"
 use separated=f"{list.as_str()}\\"
 use empty=f"{list.as_str()}\\\x83\x5c"
 use absent=f"{list.as_str()}\\missing"
 use regular=f"{list.as_str()}\\leaf.txt"
 bare=listing(list.as_str())
 slash=listing(separated.as_str())
 zero=empty_dir(empty.as_str())
 invalid=reject_dir(absent.as_str())&&reject_dir(regular.as_str())
 io.println(f"listing bare={bare} separator={slash} empty={zero} invalid={invalid}")
'''


def extended(path):
    if path.startswith("\\\\?\\"):
        return path
    if path.startswith("\\\\"):
        return "\\\\?\\UNC\\" + path[2:]
    return "\\\\?\\" + path


def windows_bytes(path):
    return '"' + "".join(f"\\x{byte:02x}" for byte in path.encode("cp932")) + '"'


def units(path):
    return len(path.encode("utf-16-le")) // 2


def fixture(base):
    short = base + "short\\ソ\\ャ\\"
    segment = "a" * (244 - units(base + "\\ソ\\ャ\\"))
    long = base + segment + "\\ソ\\ャ\\"
    assert segment and units(long) == 244, (base, long)
    assert units(long + "atomicソ") < 260 < units(long) + 38
    assert min(units(long + name) for name in (MIX_IN, MIX_OUT, "directory-crossing-max-path")) > 260
    source = SOURCE
    for name, value in (("SHORT", short), ("LONG", long), ("MIX_IN", MIX_IN), ("MIX_OUT", MIX_OUT)):
        source = source.replace(f"@{name}@", windows_bytes(value))
    source = source.replace("@LIST_DIR@", windows_bytes(LIST_DIR)[1:-1])
    assert units(long + LIST_DIR) > 260
    return source, segment


def exercise(exe, case, segment, runner, settings):
    host = Path(extended(str(case))) if os.name == "nt" else case
    stages = [host / f"{base}/{PAIR}" for base in ("ordinary", "short", segment)]
    mixed = host / "mixed"
    originals = {}
    try:
        for d in stages:
            d.mkdir(parents=True)
            for name, data in (("sourceャ", PAYLOAD), ("copyソ", OLD), ("atomicソ", OLD), ("cancelソ", OLD)):
                (d / name).write_bytes(data)
            original = (d / "sourceャ").stat()
            originals[d] = (original.st_ino, original.st_mtime_ns)
        mixed.mkdir()
        (mixed / "sourceャ").write_bytes(b"ordinary\0input")
        (mixed / "targetソ").write_bytes(OLD)
        (mixed / "spare").write_bytes(OLD)
        (stages[-1] / MIX_IN).write_bytes(b"extended\0input")
        (stages[-1] / MIX_OUT).write_bytes(OLD)
        listing = stages[-1] / LIST_DIR
        (listing / "ソ").mkdir(parents=True)
        long_names = tuple(prefix + "ソ" * 84 for prefix in "abc")
        assert sum(len(name.encode("cp932")) + 2 for name in long_names) > 512
        for name in ("leaf.txt", *long_names):
            (listing / name).write_bytes(name.encode("cp932"))
        run = subprocess.run([*runner, exe], cwd=case, env=settings, capture_output=True, timeout=45)
        expected = [
            label + b" same=true copy=true atomic=true discard=true"
            for label in (b"ordinary", b"extended-short", b"extended-long")
        ] + [b"mixed into=true out=true failed=true stat=true dir=true",
             b"listing bare=true separator=true empty=true invalid=true"]
        assert run.returncode == 0 and not run.stderr and run.stdout.splitlines() == expected, (
            run.returncode, run.stdout, run.stderr
        )
        for d in stages:
            contents = {"atomicソ": PAYLOAD, "copyソ": PAYLOAD, "cancelソ": OLD, "sourceャ": PAYLOAD}
            if d == stages[-1]:
                contents[MIX_OUT] = b"ordinary\0input"
            directories = {LIST_DIR} if d == stages[-1] else set()
            assert {p.name for p in d.iterdir()} == contents.keys() | directories, d
            assert all((d / name).read_bytes() == data for name, data in contents.items()), d
            after = (d / "sourceャ").stat()
            assert (after.st_ino, after.st_mtime_ns) == originals[d], d
        assert {p.name for p in listing.iterdir()} == {"leaf.txt", "ソ", *long_names}
        assert not any((listing / "ソ").iterdir())
        assert {p.name: p.read_bytes() for p in mixed.iterdir()} == {"targetソ": b"extended\0input", "spare": OLD}
    finally:
        if host.exists():
            shutil.rmtree(host)


def check(qq, sdk, root, wine, allow_no_wine):
    if (os.name != "nt" and allow_no_wine and wine is None and not shutil.which("wine64")
            and not Path("/usr/lib/wine/wine64").is_file()):
        runner, settings, server = None, None, None
    else:
        runner, settings, server = windows_runner(root, wine)
    errors = []
    try:
        for label, release in (("dev", False), ("release", True)):
            case = (root / "wine" / "drive_c" if runner else root) / f"qq-staging-{label}"
            win_case = str(case) if os.name == "nt" else rf"C:\{case.name}"
            program, segment = fixture(extended(win_case) + "\\")
            src, exe, receipt = (root / f"{label}.{suffix}" for suffix in ("qq", "exe", "json"))
            src.write_text(program, encoding="ascii")
            flags = ["--release"] if release else []
            build_env = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE="1")
            subprocess.run([qq, "build", "-t", TARGET, *flags, "--verify-output", "--receipt", receipt,
                            "-o", exe, src], env=build_env, cwd=root, check=True, timeout=60)
            verified_artifact(receipt.read_bytes(), exe, TARGET, release)
            if runner is not None:
                try:
                    exercise(exe, case, segment, runner, settings)
                except AssertionError as exc:
                    errors.append(f"{label} {exc}")
    finally:
        if server and Path(server).is_file():
            subprocess.run([server, "-k"], env=settings, capture_output=True, timeout=15)
    if errors:
        raise AssertionError("\n".join(errors))
    if runner is None:
        print("PASS both Win64 staging receipts. Wine unavailable for CP932 execution.")
    else:
        print("PASS both Win64 profiles for staged writes, mixed renames, metadata and long directory listings.")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / ("qq.exe" if os.name == "nt" else "qq"))
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    parser.add_argument("--wine", type=Path)
    parser.add_argument("--allow-no-wine", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_win_extended_staging_") as tmp:
        check(args.qq.resolve(), args.std.resolve(), Path(tmp).resolve(), args.wine, args.allow_no_wine)
