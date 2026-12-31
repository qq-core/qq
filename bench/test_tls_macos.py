#!/usr/bin/env python3
"""Exercise macOS server policy, cleanup and target selection without editing a trust store."""
import argparse
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
DOUBLE = ROOT / "bench" / "tls_macos_double.c"
MACOS = "defined(__APPLE__) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__)"
LOADER = ("dlopen", "dlsym", "dlclose")
ENTRY = """import std/_policy_fixture
import std/os

main() int uses io alloc: _policy_fixture.trial(os.argv(1))
"""
FIXTURE = """import std/_tls_trust
import std/_tls_trust_fixtures as certs
import std/_tls_x509

trial(mode str) int uses io alloc:
 use ld=certs.rsa_leaf() !_ {return 3}
 use rd=certs.rsa_root() !_ {return 4}
 leaf=_tls_x509.parse_cert(ld.as_str()) else return 5
 root=_tls_x509.parse_cert(rd.as_str()) else return 6
 chain _tls_x509.Certificate[2]=[leaf,root]
 host=if mode=="wrong": "wrong.example.test" elif mode=="dot": "api.example.test." else: "api.example.test"
 now=if mode=="time": 1 else: 1_830_297_600
 n=if mode=="empty": 0 else: 2
 if _tls_trust.verify_macos_chain(chain[..n],host,now as int): return 0
 1
"""
LOOKALIKE = """_open(path const *byte,mode i32) *byte uses io mem: 0 as *byte
_lookup(handle *byte,name const *byte) *byte uses io mem: 0 as *byte
_close(handle *byte) i32 uses io mem: -1

main() int uses io mem:
 h=_open("/test\\0".ptr,6)
 _close(_lookup(h,"entry\\0".ptr)) as int+1
"""


def build(qq, work, name, target, source):
    output = work / name
    cmd = [qq, "build", "--release", "-t", target, "-o", output]
    if target == "aarch64":
        cmd.append("--verify-output")
    settings = dict(os.environ, QQ_STD=str(work / "std"), QQ_NO_CACHE="1")
    subprocess.run([*cmd, source], cwd=work, env=settings, timeout=90, check=True)
    return output


def bindings(data, expected):
    found = {name for name in LOADER if name.encode() in data}
    if found != (set(LOADER) if expected else set()):
        raise AssertionError(f"Unexpected platform bindings {sorted(found)}")


def run_case(exe, mode, fault):
    settings = dict(os.environ, QQ_TEST_TLS_CASE=str(fault))
    result = subprocess.run([exe, mode], env=settings, capture_output=True, timeout=10)
    if result.returncode != int(fault != 0) or result.stdout or result.stderr:
        raise AssertionError((mode, fault, result.returncode, result.stdout, result.stderr))


def hosted(compiler, work, src, cc, sanitize):
    generated = build(compiler, work, "client.c", "c11", src)
    text = generated.read_text(encoding="utf-8")
    bindings(text.encode(), True)
    if text.count(f"#if {MACOS}") != len(LOADER) or text.count(f"#elif {MACOS}") != 1:
        raise AssertionError("Expected a Darwin ABI query and guarded open, lookup and close")
    # Simulate macOS only for the process ABI and framework imports. Leave the SDK unchanged.
    generated.write_text(text.replace(MACOS, "1"), encoding="utf-8")
    exe = work / "client"
    flags = ["-fsanitize=address,undefined", "-fno-sanitize-recover=all"] if sanitize else []
    wrap = [f"-D{name}=qq_test_{name}" for name in LOADER]
    subprocess.run([cc, "-O2", "-std=gnu11", *flags, generated, DOUBLE, *wrap, "-lm", "-pthread", "-o", exe],
                   cwd=work, check=True, timeout=90)
    for mode in ("wrong", "time", "empty"):
        run_case(exe, mode, -1)
    run_case(exe, "dot", 0)
    for fault in range(27):
        run_case(exe, "normal", fault)
    shadow = work / "_darwin_loader.qq"
    shadow.write_text(LOOKALIKE, encoding="utf-8")
    bindings(build(compiler, work, "ordinary.c", "c11", shadow).read_bytes(), False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    parser.add_argument("--qqc", type=Path, default=ROOT / "target" / "release" / "qqc")
    parser.add_argument("--cc", default="clang")
    parser.add_argument("--sanitize", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-tls-macos-") as temp:
        work = Path(temp)
        sdk = work / "std"
        shutil.copytree(ROOT / "std", sdk, symlinks=True)
        src = work / "client.qq"
        src.write_text(ENTRY, encoding="utf-8")
        (sdk / "_policy_fixture.qq").write_text(FIXTURE, encoding="utf-8")
        # Exercise the actual target selection and loader relocations before simulating the host.
        for target in ("aarch64", "x86_64-linux", "riscv64-linux", "x86_64-windows"):
            image = build(args.qq.resolve(), work, target, target, src).read_bytes()
            bindings(image, target == "aarch64")
            if b"/usr/bin/security" in image:
                raise AssertionError("The policy still depends on a command")
        for compiler in (args.qq.resolve(), args.qqc.resolve()):
            hosted(compiler, work, src, args.cc, args.sanitize)
            print(f"PASS {compiler.name} macOS policy and 31 lifecycle cases")


if __name__ == "__main__":
    main()
