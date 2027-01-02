"""Check direct Linux launches and selected tests with and without C link inputs."""

import argparse
import os
import platform
import subprocess
import tempfile
from pathlib import Path
from unittest.mock import patch

from test_dap import ROOT, require, session

SOURCE = """probe(n uint) uint:
 doubled=n*2
 result=doubled+5
 result

main() uses io:
 print_u(probe(args_len()+5))

test "also selected":
 assert(false)

test "selected":
 assert(probe(7)==19)
"""
PAYLOAD = """read(n uint) uint!bad(uint):
 if n==0: fail bad(41)
 n

test "also selected": assert(false)

test "selected":
 value=read(0) catch bad(v): v
 assert(value==41)
"""
ARCH = {"x86_64": 62, "aarch64": 183, "riscv64": 243}


def debug(opts, src, **selector):
    with session(opts, src.parent) as client:
        thread, top = client.stop_at(src.name, src, 3, direct=True, **selector)
        require("probe" in top["name"], top)
        # GDB 14 can report a module path without sending a process event.
        module = top.get("moduleId")
        if not isinstance(module, str) or not Path(module).is_absolute():
            module = client.event("process")["name"]
        binary = Path(module).read_bytes()
        arch = int.from_bytes(binary[18:20], "little")
        require(binary[:4] == b"\x7fELF" and arch == ARCH[platform.machine()], binary[:20])
        require(b".debug_loc\0" in binary and b".interp\0" not in binary, module)
        n = 7 if selector else 6
        require(int(client.watch(top, "doubled + n")) == 3 * n, top)
        client.request("next", threadId=thread)
        stop = client.event("stopped")
        require(stop["reason"] == "step", stop)
        after = client.request("stackTrace", threadId=thread)["stackFrames"][0]
        require(after["line"] == 4 and int(client.watch(after, "result")) == 2 * n + 5, after)
        client.finish(thread)


def working_directory(opts, folder):
    # The adapter, compiler and inferior can have different working
    # directories. A same-named file must not take the breakpoint.
    source = folder / 'src "quoted"' / "sample with spaces.qq"
    runtime = source.parent / "nested data" / "deep path"
    runtime.mkdir(parents=True)
    sibling = folder / "sibling"
    sibling.mkdir()
    source.write_text(
        """import std/os

main() uses io alloc:
 use here=os.cwd() !_: return
 assert(here.as_str()==arg(1))
""",
        encoding="utf-8",
    )
    for other in (runtime, sibling):
        (other / source.name).write_text("main(): missing()\n", encoding="utf-8")
    for adapter_dir in (source.parent, sibling):
        with session(opts, adapter_dir) as client:
            thread, _ = client.stop_at(str(source), source, 5, direct=True, cwd=str(runtime), args=[str(runtime)])
            client.finish(thread)


def package(opts, folder):
    # The entry directory need not contain all the files in a package.
    # A breakpoint must distinguish sibling modules with the same basename.
    project = folder / "outside package"
    src = project / "src"
    entry = src / "app" / "main.qq"
    entry.parent.mkdir(parents=True)
    (project / "qq.toml").write_text(
        'name = "sample"\nversion = "0.1.0"\nentry = "src/app/main.qq"\nsrc = "src"\n',
        encoding="utf-8",
    )
    entry.write_text(
        """import one/item as a
import two/item as b

main():
 assert(a.value(1)==2)
 assert(b.value(2)==3)

test "selected":
 main()
""",
        encoding="utf-8",
    )
    for directory in ("one", "two"):
        source = src / directory / "item.qq"
        source.parent.mkdir()
        source.write_text(
            'value(n uint) uint:\n result=n+1\n result\n\ntest "selected": assert(false)\n',
            encoding="utf-8",
        )
    adapter = folder / "client"
    adapter.mkdir()
    for adapter_dir, selector in ((adapter, {}), (entry.parent, {"test": "selected"})):
        with session(opts, adapter_dir) as client:
            thread, top = client.stop_at(str(entry), src / "two/item.qq", 2, cwd=str(folder), direct=True, **selector)
            require(int(client.watch(top, "n")) == 2, top)
            client.finish(thread)


def dependencies(opts, folder):
    # All three modules share a basename. A package path can climb one or
    # more levels out of the source root before descending into a dependency.
    project = folder / "packages/team/app"
    sources = (project / "src", project.parent / "shared", project.parent.parent / "outer")
    for root in sources:
        root.mkdir(parents=True)
        (root / "lib.qq").write_text("twice(n uint) uint:\n result=n+n\n result\n", encoding="utf-8")
        if root != sources[0]:
            (root / "qq.toml").write_text(f'name="{root.name}"\nversion="0.1.0"\n', encoding="utf-8")
    (project / "qq.toml").write_text(
        'name="app"\nversion="0.1.0"\nentry="src/main.qq"\nsrc="src"\n'
        '[deps]\nshared={path="../shared"}\nouter={path="../../outer"}\n',
        encoding="utf-8",
    )
    entry = sources[0] / "main.qq"
    entry.write_text(
        'import lib as here\nimport shared\nimport outer\n\ntest "paths":\n'
        " assert(here.twice(2)==4)\n assert(shared.twice(3)==6)\n assert(outer.twice(4)==8)\n",
        encoding="utf-8",
    )
    subprocess.run([opts.qq, "sync"], cwd=project, check=True, timeout=15)
    for value, directory in enumerate(sources, 2):
        with session(opts, folder) as client:
            thread, top = client.stop_at(str(entry), directory / "lib.qq", 2, test="paths", direct=True)
            require(int(client.watch(top, "n")) == value, top)
            client.finish(thread)


def standard_library(opts, folder):
    # The recorded std/ path belongs to the SDK even when a stale local
    # copy exists. A step without a breakpoint must also open the right file.
    source = folder / "step/main.qq"
    source.parent.mkdir()
    source.write_text(
        "import std/str\nmain() uses io:\n a=arg(0)\n assert(str.eq_ignore_ascii(a,a))\n",
        encoding="utf-8",
    )
    local = folder / "std"
    local.mkdir()
    for name in ("str.qq", "_str_tokens.qq"):
        (local / name).write_text("stale\n", encoding="utf-8")
    step_into(opts, folder, source, "_str_tokens.qq")

    # An actual project entry can have the same relative path as the
    # installed module it imports. Check both stack frames after the step.
    entry = folder / "std/fs.qq"
    entry.write_text(
        "import std/fs as sdk\nmain() uses io:\n a=arg(0)\n print_u(sdk.path_kind(a) as uint)\n",
        encoding="utf-8",
    )
    step_into(opts, folder, entry, "fs.qq")


def step_into(opts, folder, source, module):
    sdk = ROOT / "std"
    with patch.dict(os.environ, QQ_STD=str(sdk)), session(opts, folder) as client:
        thread, _ = client.stop_at(str(source), source, 4, direct=True)
        client.request("stepIn", threadId=thread)
        stop = client.event("stopped")
        require(stop["reason"] == "step", stop)
        frames = client.request("stackTrace", threadId=thread)["stackFrames"]
        require(Path(frames[0]["source"]["path"]).samefile(sdk / module), frames)
        require(Path(frames[1]["source"]["path"]).samefile(source), frames)
        client.finish(thread)


def selected(opts, src, direct):
    line = PAYLOAD.splitlines().index(" assert(value==41)") + 1
    with session(opts, src.parent) as client:
        thread, top = client.stop_at(src.name, src, line, direct=direct, test="selected")
        require(int(client.watch(top, "value")) == 41, top)
        client.finish(thread)


def link_inputs(opts, folder):
    folder.mkdir()
    src = folder / "main.qq"
    # A search directory alone needs no C linker. Adding a source requires one.
    manifest = folder / "qq.toml"
    package = 'name = "maths"\nversion = "0.1.0"\nentry = "main.qq"\n[link]\nsearch = ["."]\n'
    src.write_text(PAYLOAD, encoding="utf-8")
    selected(opts, src, True)
    manifest.write_text(package, encoding="utf-8")
    selected(opts, src, True)
    manifest.write_text(package + 'c_sources = ["answer.c"]\n', encoding="utf-8")
    (folder / "answer.c").write_text("int qq_answer(void) { return 41; }\n", encoding="utf-8")
    src.write_text(PAYLOAD + ' assert(answer()==41)\n\nextern "qq_answer" answer() i32 uses io\n', encoding="utf-8")
    with session(opts, src.parent) as client:
        launch = client.send("launch", program=src.name, direct=True, test="selected")
        done = client.send("configurationDone")
        error = client.wait("request_seq", launch)
        require(not error["success"] and "omit direct" in error["message"], error)
        client.response(done)
    selected(opts, src, False)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["gdb", "lldb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq direct ") as td:
        src = Path(td) / "main.qq"
        src.write_text(SOURCE, encoding="utf-8")
        clang = Path(td) / "clang"
        clang.write_text("#!/bin/sh\nexit 1\n", encoding="utf-8")
        clang.chmod(0o755)
        with patch.dict(os.environ, PATH=td + os.pathsep + os.environ["PATH"]):
            debug(opts, src)
            debug(opts, src, test="selected")
            debug(opts, src, testLine=12)
            working_directory(opts, Path(td))
            package(opts, Path(td))
            dependencies(opts, Path(td))
            standard_library(opts, Path(td))
            with session(opts, src.parent) as client:
                seq = client.send("launch", program=src.name, direct="true")
                reply = client.wait("request_seq", seq)
                require(not reply["success"] and "direct" in reply["message"], reply)
        link_inputs(opts, Path(td) / "selected test")
    print("PASS", opts.adapter, platform.machine(), "direct program, selected tests, C link inputs and stepping")


if __name__ == "__main__":
    main()
