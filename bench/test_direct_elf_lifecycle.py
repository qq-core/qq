#!/usr/bin/env python3
"""Run ELF shared-library initialization and finalization around qq main."""

import argparse
import os
from pathlib import Path
import re
import shutil
import subprocess
import tempfile

from direct_host import direct_runner, verified_artifact
from validate_bins import _objdump_cmd

ROOT = Path(__file__).resolve().parents[1]
FIXTURES = ROOT / "bench/fixtures"
TARGETS = {
    "x86_64-linux": "/lib64/ld-linux-x86-64.so.2",
    "aarch64-linux": "/lib/ld-linux-aarch64.so.1",
}
FRONT = "libqq-lifecycle-front.so.1"
STATE = "libqq-lifecycle-state.so.1"
OUTPUT = b"state-init\nfront-init\nmain\nc-atexit\nfront-fini\nfini-callback\nstate-fini\n"
SOURCE = """\
extern "qq_test_lifecycle" lifecycle(cb fn(i32) i32) i32 uses mem

report(value i32) i32 uses io:
 if value!=41: return 0
 puts("fini-callback")
 73

extern setenv(k,v const *byte,replace i32) i32 uses io mem
extern clearenv() i32 uses io mem

main() int uses io mem:
 if lifecycle(report)!=41: return 90
 if setenv("QQ_LIFECYCLE\\0".ptr,"new\\0".ptr,1)!=0||getenv("QQ_LIFECYCLE")!="new": return 91
 if clearenv()!=0||getenv("QQ_LIFECYCLE")!=none: return 92
 puts("main")
 if args_len()>1: exit(17)
 17
"""


def run(command, *, cwd, settings, code=0):
    result = subprocess.run(command, cwd=cwd, env=settings, capture_output=True, timeout=60)
    if result.returncode != code:
        raise AssertionError((command, result.returncode, result.stdout, result.stderr))
    return result


def hosted_tools(target):
    prefix = direct_runner(target, ROOT, test_driver=True)
    if prefix is None:
        return None
    toolchain = target + "-gnu"
    compiler = shutil.which(toolchain + "-gcc")
    if not prefix:
        compiler = compiler or shutil.which("cc")
    sysroot = Path("/usr") / toolchain if prefix else Path("/")
    if not compiler or not (sysroot / TARGETS[target][1:]).is_file():
        return None
    return compiler, (*prefix, "-L", str(sysroot)) if prefix else ()


def build_libraries(compiler, work, settings):
    libs = work / "lib"
    libs.mkdir()
    flags = (compiler, "-std=c11", "-O2", "-fPIC", "-shared", "-Wl,-z,now,--no-undefined")
    run([*flags, f"-Wl,-soname,{STATE}", FIXTURES / "direct_elf_lifecycle_state.c", "-o", libs / STATE],
        cwd=work, settings=settings)
    run([*flags, f"-Wl,-soname,{FRONT}", FIXTURES / "direct_elf_lifecycle_front.c", "-L", libs,
         f"-l:{STATE}", "-Wl,-rpath,$ORIGIN", "-o", libs / FRONT], cwd=work, settings=settings)
    return libs


def inspect(binary, work, settings):
    if readelf := shutil.which("readelf"):
        report = run([readelf, "-W", "-d", "-r", "-s", binary], cwd=work, settings=settings).stdout
        needed = re.findall(rb"\(NEEDED\).*?\[([^]]+)\]", report)
        if not needed or needed[0] != FRONT.encode() or STATE.encode() in needed:
            raise AssertionError((binary, needed))
        if not re.search(rb"JUMP_SLOT\s+\S+\s+qq_test_lifecycle\s+\+ 0", report):
            raise AssertionError((binary, report))
    tool = _objdump_cmd()
    if Path(tool).name.startswith("llvm-objdump"):
        dump = run([tool, "-d", "--section=.plt", binary], cwd=work, settings=settings).stdout
        if b"<qq_test_lifecycle@plt>" not in dump:
            raise AssertionError((binary, dump))


def exercise(qq, target, tools, work):
    host = {"PATH": os.environ.get("PATH", os.defpath), "LC_ALL": "C"}
    compiler, runner = tools
    libs = build_libraries(compiler, work, host)
    empty = work / "empty"
    empty.mkdir()
    build = {"PATH": str(empty), "LC_ALL": "C", "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    runtime = {"PATH": str(empty), "LC_ALL": "C"}
    if runner:
        runner += ("-E", f"LD_LIBRARY_PATH={libs}")
    else:
        runtime["LD_LIBRARY_PATH"] = str(libs)

    source = work / "main.qq"
    source.write_text(SOURCE, encoding="utf-8")
    manifest = work / "qq.toml"
    project = 'name = "elf-lifecycle"\n'
    for release in (False, True):
        mode = "release" if release else "checked"
        if release:
            manifest.write_text(project + f'\n[link]\nlibs = ["{FRONT}"]\n', encoding="utf-8")
            flags = ("--release",)
        else:
            manifest.write_text(project, encoding="utf-8")
            flags = ("-l", FRONT)
        binary, receipt = work / mode, work / f"{mode}.json"
        run([qq, "build", "-t", target, "--verify-output", "--receipt", receipt,
             *flags, "-o", binary, source], cwd=work, settings=build)
        verified_artifact(receipt.read_text(encoding="utf-8"), binary, target, release)
        inspect(binary, work, host)
        for args in ((), ("exit",)):
            result = run([*runner, binary, *args], cwd=work, settings=runtime, code=17)
            if result.stdout != OUTPUT or result.stderr:
                raise AssertionError((target, mode, args, result.stdout, result.stderr))
        print(f"PASS {target} {mode} ELF constructors, TLS, atexit and finalizers")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS, action="append")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-elf-lifecycle-") as directory:
        root = Path(directory).resolve(strict=True)
        for target in dict.fromkeys(args.target or TARGETS):
            tools = hosted_tools(target)
            if tools is None:
                if args.target:
                    parser.error(f"{target} requires a C compiler and a glibc Linux runner")
                print(f"SKIP {target} requires a C compiler and a glibc Linux runner")
                continue
            work = root / target
            work.mkdir()
            exercise(args.qq.resolve(), target, tools, work)


if __name__ == "__main__":
    main()
