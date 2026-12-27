#!/usr/bin/env python3
"""Verify the Wasm image and exercise Linux filename bytes through its Node launcher."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile

from direct_host import unique_fields
from verify_receipts import build_probe, check_receipt_schema, replay_counts


ROOT = Path(__file__).resolve().parents[1]
TARGET = "wasm32"
PAYLOAD = b"file payload"
SOURCE = r"""import std/fs
import std/str

probe(dir, want, moved str) int uses io alloc:
 ls=fs.list_dir(dir) !io: return 1
 if ls.len()!=1||ls.kind(0)!=fs.PK_FILE: return 2
 name=ls.name(0)
 if name!=want: return 3
 p=f"{dir}/{name}"
 out=str.buf_with_cap(32)
 fs.read_into(p.as_str(),&out) !open { return 4 } !read { return 5 }
 if out.as_str()!="file payload"||!fs.exists(p.as_str())||fs.path_kind(p.as_str())!=fs.PK_FILE: return 6
 info=fs.stat(p.as_str()) !io: return 7
 if info.size!=out.len: return 8
 real=fs.real_path(p.as_str()) !io: return 9
 suffix=f"/{p.as_str()}"
 if !str.ends_with(real.as_str(),suffix.as_str()): return 10
 dst=f"{dir}/{moved}"
 fs.rename(p.as_str(),dst.as_str()) !io: return 11
 if fs.exists(p.as_str())||!fs.exists(dst.as_str()): return 12
 after=fs.list_dir(dir) !io: return 13
 if after.len()!=1||after.name(0)!=moved: return 14
 fs.remove(dst.as_str()) !io: return 15
 0

main() int uses io alloc:
 mode=arg(1)
 if mode=="ascii": return probe("ascii","name","moved")
 if mode=="utf8": return probe("utf8-\xc3\xa9","\xef\xbb\xbfname","moved-\xe2\x82\xac")
 if mode=="raw_file": return probe("raw-file","name-\xff","moved-\xfe")
 if mode=="raw_dir": return probe("raw-dir-\xff","name-\xfe","moved-\x80")
 16
"""
LAUNCHER_SOURCE = """import wasm_node

main() uses io alloc mem:
 js=wasm_node.node_runner(os.argv(1),false)
 io.print(js.as_str())
"""
CASES = (
    ("ascii", b"ascii", b"name"),
    ("utf8", b"utf8-\xc3\xa9", b"\xef\xbb\xbfname"),
    ("raw_file", b"raw-file", b"name-\xff"),
    ("raw_dir", b"raw-dir-\xff", b"name-\xfe"),
)


def build_launcher(qq, tmp, settings):
    source, launcher = tmp / "launcher.qq", tmp / "launcher"
    source.write_text(LAUNCHER_SOURCE, encoding="utf-8")
    subprocess.run(
        [qq, "build", "--release", "-t", "native", "-O2", "-o", launcher,
         ROOT / "selfhost/src/wasm_node.qq", source],
        cwd=ROOT, env=settings, check=True, timeout=60,
    )
    return launcher


def verify_image(qq, probe, source, root, settings, release):
    checked, plain = root / "checked.wasm", root / "plain.wasm"
    flags = ["--release"] if release else []
    cmd = [qq, "build", *flags, "-t", TARGET, "--strict-borrows", source]
    data = subprocess.check_output(
        [*cmd, "--verify-output", "--receipt", "-", "-o", checked],
        cwd=ROOT, env=settings, timeout=30,
    )
    proof = json.loads(data, object_pairs_hook=unique_fields)
    check_receipt_schema(proof, checked, TARGET, True)
    if proof["release"] is not release:
        raise ValueError("receipt has the wrong build profile")
    replay_counts(probe, TARGET, checked, proof)
    subprocess.run([*cmd, "-o", plain], cwd=ROOT, env=settings, check=True, timeout=30)
    if checked.read_bytes() != plain.read_bytes():
        raise ValueError("--verify-output changed the artifact")
    return checked


def run_roundtrips(launcher, checked, root, settings, profile):
    script = root / "roundtrip.cjs"
    script.write_bytes(subprocess.check_output([launcher, checked], cwd=root, env=settings, timeout=10))
    failures = []
    for case, directory, name in CASES:
        raw = os.path.join(os.fsencode(root), directory)
        os.mkdir(raw)
        with open(os.path.join(raw, name), "wb") as stream:
            stream.write(PAYLOAD)
        proc = subprocess.run(
            ["node", script, case], cwd=root, env=settings, capture_output=True, timeout=30,
        )
        remaining = os.listdir(raw)
        if proc.returncode or proc.stdout or proc.stderr or remaining:
            failures.append((profile, case, proc.returncode, proc.stdout, proc.stderr, remaining))
        else:
            print(f"PASS {profile} verified Node Wasm filename round trip for {case}")
    return failures


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = ap.parse_args()
    if sys.platform != "linux":
        print("SKIP Linux filename bytes require a Linux filesystem")
        return

    qq = args.qq.resolve()
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    failures = []
    with tempfile.TemporaryDirectory() as tmp:
        folder = Path(tmp)
        source = folder / "roundtrip.qq"
        source.write_text(SOURCE, encoding="utf-8")
        probe = build_probe(qq, ROOT, folder, settings)
        launcher = build_launcher(qq, folder, settings)
        for profile, release in (("dev", False), ("release", True)):
            root = folder / profile
            root.mkdir()
            checked = verify_image(qq, probe, source, root, settings, release)
            failures.extend(run_roundtrips(launcher, checked, root, settings, profile))
    if failures:
        raise ValueError(failures)


if __name__ == "__main__":
    main()
