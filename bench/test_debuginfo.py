#!/usr/bin/env python3
"""Check interpreter and x86-64 trap backtraces, C11 #line, DWARF and ELF64 .symtab."""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

from direct_host import direct_runner

ROOT = Path(__file__).resolve().parent.parent


def compiler_env():
    return dict(os.environ, QQ_STD=str(ROOT / "std"))


def run(cmd, cwd=ROOT):
    return subprocess.run(cmd, cwd=cwd, env=compiler_env(), capture_output=True, text=True)


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def check_frames(stderr: str, path: str, inner_line: int, main_line: int):
    frames = [s.strip() for s in stderr.splitlines() if s.strip().startswith("in ")]
    sites = [("inner", inner_line), ("outer", 6), ("main", main_line)]
    if inner_line == 3:
        sites.insert(0, ("at", 12))
    assert frames == [f"in {fn} ({path}:{n})" for fn, n in sites], stderr


def test_x64_assert_guard(qq: str, td: Path):
    target = "x86_64-linux"
    runner = direct_runner(target, ROOT)
    src, exe = td / "assert_guard.qq", td / "assert_guard"
    src.write_text(
        "fill(s str) uint:\n"
        " row uint[65]\n"
        " assert(s.len<=64)\n"
        " for i..s.len+1: row[i]=i+1\n"
        " row[s.len]\n"
        "main() uint uses io:\n"
        " if args_len()!=2: return 2\n"
        " print_u(fill(arg(1)))\n"
        " 0\n"
    )
    for opts in ([], ["--release"], ["--release", "-g"]):
        r = run([qq, "build", "-t", target, "--verify-output", *opts, "-o", exe, src])
        assert r.returncode == 0, r.stderr
        if runner is None:
            continue
        for n in (0, 1, 64):
            out = run([*runner, exe, "a" * n])
            assert (out.returncode, out.stdout, out.stderr) == (0, f"{n + 1}\n", ""), out
        trap = run([*runner, exe, "a" * 65])
        assert (trap.returncode, trap.stdout) == (1, ""), trap
        expected = "qq trap 0x01\n"
        if "-g" in opts:
            expected = (
                "qq trap 0x01 (assert)\n"
                "  in fill (assert_guard.qq:3)\n"
                "  in main (assert_guard.qq:8)\n"
            )
        elif "--release" in opts:
            expected = "qq trap 0x01 (assert) at assert_guard.qq:3\n"
        assert trap.stderr == expected, trap


def test_trap_backtraces(qq: str, td: Path):
    from verify_receipts import build_probe, build_receipt

    x64 = "x86_64-linux"
    x64_runner = direct_runner(x64, ROOT)
    env = compiler_env()
    probe = build_probe(qq, ROOT, td, env, direct=x64_runner == ())

    def build_checked(src, exe, *, release=False):
        # Relative DWARF paths depend on the compilation directory.
        build_receipt(qq, probe, x64, src, exe, env, release=release, debug=True, cwd=ROOT)

    # Repeated checks of the same kind and calls to the same function need distinct source locations.
    p = td / "oob.qq"
    p.write_text(
        "inner(xs const []uint, i uint) uint:\n"
        " assert(i != 2)\n"
        " if i == 3: return at(xs, i) + 1\n"
        " xs[i]\n"
        "outer(xs const []uint, i uint) uint:\n"
        " inner(xs, i) + 1\n"
        "main() uses io:\n"
        " a = [11, 22, 33]\n"
        " n = args_len()\n"
        " if n == 1: print_u(outer(a, 0xffff_ffff_ffff_ffff))\n"
        " else: print_u(outer(a, n))\n"
        "at(xs const []uint, i uint) uint: xs[i]\n"
    )
    r = run([qq, "run", "-t", "interp", str(p)])
    assert r.returncode == 1, r
    assert r.stderr.startswith(f"qq trap 5 (bounds) at {p}:4"), r.stderr
    check_frames(r.stderr, str(p), 4, 10)
    for target in ("aarch64-linux", "riscv64-linux"):
        runner = direct_runner(target, ROOT)
        if runner is None:
            continue
        exe = td / f"trap_{target}"
        c = run([qq, "build", "-t", target, "--release", "-g", "--verify-output", "-o", str(exe), str(p)])
        assert c.returncode == 0, c.stderr
        trace = run([*runner, str(exe)])
        assert trace.returncode == 1, trace
        assert trace.stderr.startswith("qq trap 0x05 (bounds)\n"), trace.stderr
        assert "index 18446744073709551615 >= len 3\n" in trace.stderr, trace.stderr
        check_frames(trace.stderr, p.name, 4, 10)
    test_x64_traps(qq, p, build_checked)
    test_x64_assert_guard(qq, td)

    rec = td / "rec.qq"
    rec.write_text(
        "boom(n uint) uint:\n"
        " if n == 0: assert(false)\n"
        " boom(n - 1) + 1\n"
        "main() uint: boom(80)\n"
    )
    r2 = run([qq, "run", "-t", "interp", str(rec)])
    assert r2.returncode == 1, r2
    assert "qq trap 1 (assert)" in r2.stderr, r2.stderr
    assert "... (stack truncated)" in r2.stderr, r2.stderr
    for target in ("aarch64-linux", "riscv64-linux"):
        runner = direct_runner(target, ROOT)
        if runner is None:
            continue
        exe = td / f"rec_{target}"
        c = run([qq, "build", "-t", target, "--release", "-g", "--verify-output", "-o", exe, rec])
        assert c.returncode == 0, c.stderr
        trace = run([*runner, str(exe)])
        assert trace.returncode == 1, trace
        assert trace.stderr.count("  in boom (rec.qq:") == 64, trace.stderr
        assert trace.stderr.endswith("  ... (stack truncated)\n"), trace.stderr
    if x64_runner is not None:
        exe = td / "rec"
        build_checked(rec, exe, release=True)
        trace = run([*x64_runner, exe])
        assert trace.returncode == 1, trace
        assert trace.stderr.count("  in boom (rec.qq:") == 64, trace.stderr
        assert trace.stderr.endswith("  ... (stack truncated)\n"), trace.stderr


def test_interp_division_sites(qq: str, td: Path):
    p = td / "division_sites.qq"
    p.write_text(
        "read(n,d uint,rem bool) uint:\n"
        " if rem: return (\n"
        "  (n%d)*2\n"
        " )\n"
        " return (\n"
        "  1+n/d\n"
        " )\n"
        "main() uses io:\n"
        " n=args_len()\n"
        " print_u(read(11,n>>2,n==2))\n"
    )
    for args, line in (([], 6), (["remainder"], 3)):
        r = run([qq, "run", "-t", "interp", str(p), "--", *args])
        assert (r.returncode, r.stdout, r.stderr) == (
            1,
            "",
            f"qq trap 16 (div0) at {p}:{line}\n  in read ({p}:{line})\n  in main ({p}:10)\n",
        ), r
    ok = run([qq, "run", "-t", "interp", str(p), "--", "one", "two", "three"])
    assert (ok.returncode, ok.stdout, ok.stderr) == (0, "12\n", ""), ok


def build_elf_pair(qq: str, p: Path, target: str, build_checked=None):
    td = p.parent
    plain, g1, g2 = (td / (target + suffix) for suffix in ("_plain", "_g1", "_g2"))
    cmd = [qq, "build", "-t", target]
    for dest, flags in ((plain, []), (g1, ["-g"]), (g2, ["--debug", "--verify-output"])):
        if dest == g2 and build_checked is not None:
            build_checked(p, dest)
            continue
        r = run([*cmd, *flags, "-o", str(dest), str(p)])
        assert r.returncode == 0, r.stderr
    assert sha256(g1) == sha256(g2), f"{target} -g and verified --debug builds differ"
    return plain, g2


def test_x64_traps(qq: str, p: Path, build_checked):
    target = "x86_64-linux"
    plain, debug = build_elf_pair(qq, p, target, build_checked)
    assert p.parent.name.encode() not in debug.read_bytes(), "source directory leaked"
    runner = direct_runner(target, ROOT)
    if runner is None:
        return
    compact = run([*runner, str(plain)])
    assert compact.returncode == 1 and compact.stderr == "qq trap 0x05\n", compact
    for args, reason, inner_line, main_line, index in (
        ([], "0x05 (bounds)", 4, 10, 2**64 - 1),
        (["a"], "0x01 (assert)", 2, 11, None),
        (["a", "b"], "0x05 (bounds)", 3, 11, 3),
    ):
        r = run([*runner, str(debug), *args])
        assert r.returncode == 1 and r.stderr.startswith(f"qq trap {reason}"), r
        if index is not None:
            assert f"index {index} >= len 3" in r.stderr, r.stderr
        check_frames(r.stderr, p.name, inner_line, main_line)


def build_x64_oom(qq: str, td: Path, name: str, source: str, debug=True):
    src, exe = td / f"{name}.qq", td / (name + ("_debug" if debug else "_plain"))
    src.write_text(source)
    flags = ["-g"] if debug else []
    build = run([qq, "build", "-t", "x86_64-linux", "--release", "--verify-output",
                 *flags, "-o", str(exe), str(src)])
    assert build.returncode == 0, build.stderr
    return exe


def test_x64_oom_sites(qq: str, td: Path, runner):
    source = """recur(n uint, p *byte) uint uses alloc:
 if n > 0: return recur(n-1,p)+1
 _=trust { realloc(p,0x8000_0000_0000_0000) }
 0
main() uint uses alloc io:
 if args_len()==1:
  _=trust { alloc(0x8000_0000_0000_0000) }
  return 2
 p=trust { alloc(8) }
 f=recur
 f(if args_len()==2: 3 else: 80,p)
"""
    debug = build_x64_oom(qq, td, "oom_sites", source)
    plain = build_x64_oom(qq, td, "oom_sites", source, debug=False)
    compact = run([*runner, plain])
    assert (compact.returncode, compact.stdout, compact.stderr) == (1, "", "qq trap 0x12\n"), compact
    header = "qq trap 0x12 (oom)\n"
    recur = "  in recur (oom_sites.qq:2)\n"
    for argv, expected in (
        ([], "  in main (oom_sites.qq:7)\n"),
        (["x"], "  in recur (oom_sites.qq:3)\n" + recur * 3 + "  in main (oom_sites.qq:11)\n"),
        (["x", "y"], "  in recur (oom_sites.qq:3)\n" + recur * 63 + "  ... (stack truncated)\n"),
    ):
        trace = run([*runner, debug, *argv])
        assert (trace.returncode, trace.stdout, trace.stderr) == (1, "", header + expected), trace

    startup = build_x64_oom(qq, td, "oom_startup", """initial() uint:
 n=0
 for i..4: n+=i
 n
mut value=initial()
main() uint uses alloc state:
 if value!=6: return 2
 _=trust { alloc(0x8000_0000_0000_0000) }
 0
""")
    trace = run([*runner, startup])
    expected = header + "  in main (oom_startup.qq:8)\n"
    assert (trace.returncode, trace.stdout, trace.stderr) == (1, "", expected), trace


def run_x64_oom_after_ready(exe: Path, *args):
    import resource
    import select

    with subprocess.Popen([exe, *args], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE) as proc:
        try:
            ready, _, _ = select.select([proc.stdout], [], [], 10)
            assert ready and proc.stdout.read(1) == b"R", "allocation fixture did not reach its gate"
            status = Path(f"/proc/{proc.pid}/status").read_text()
            vm_kib = next(int(line.split()[1]) for line in status.splitlines() if line.startswith("VmSize:"))
            cap = (vm_kib + 32) * 1024
            resource.prlimit(proc.pid, resource.RLIMIT_AS, (cap, cap))
            stdout, stderr = proc.communicate(b"x", timeout=10)
            return proc.returncode, stdout, stderr.decode()
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()


def test_x64_oom_mmap(qq: str, td: Path):
    realloc = build_x64_oom(qq, td, "oom_realloc", """main() uint uses alloc io mem sync:
 p=trust { alloc(64) }
 _=write_fd(1,"R".ptr,1)
 gate byte=0
 _=read_fd(0,&gate,1)
 if args_len()==2:
  _=mutex_new()
  return 2
 _=trust { realloc(p,40000) }
 3
""")
    trace = run_x64_oom_after_ready(realloc)
    assert trace == (1, b"", "qq trap 0x12 (oom)\n  in main (oom_realloc.qq:9)\n"), trace
    # Allocating inside an unrecorded runtime helper keeps the compact reason.
    trace = run_x64_oom_after_ready(realloc, "mutex")
    assert trace == (1, b"", "qq trap 0x12\n"), trace

    worker = build_x64_oom(qq, td, "oom_worker", """worker(n uint) uses alloc io mem:
 _=write_fd(1,"R".ptr,1)
 gate byte=0
 _=read_fd(0,&gate,1)
 _=trust { alloc(n) }
main() uint uses alloc io mem sync:
 h=thread_spawn(worker,40000)
 if h==0: return 2
 _=thread_join(h)
 3
""")
    trace = run_x64_oom_after_ready(worker)
    assert trace == (1, b"", "qq trap 0x12 (oom)\n  in worker (oom_worker.qq:5)\n"), trace


def check_dsym(image: Path, source: str) -> str:
    dwarf = Path(f"{image}.dSYM") / "Contents" / "Resources" / "DWARF" / image.name
    uuids = run(["xcrun", "dwarfdump", "--uuid", str(image), str(dwarf)])
    ids = [row.split()[1] for row in uuids.stdout.splitlines() if row.startswith("UUID:")]
    assert uuids.returncode == 0 and len(ids) == 2 and ids[0] == ids[1], uuids
    lines = run(["xcrun", "dwarfdump", "--debug-line", str(dwarf)])
    assert lines.returncode == 0 and source in lines.stdout, lines
    return ids[0]


def test_c11_and_native_debuginfo(qq: str, td: Path):
    # A user directory named std is distinct from the selected SDK.
    p = td / "std" / "dbg.qq"
    p.parent.mkdir()
    p.write_text(
        "foo(x uint) uint: math.max_u(x, 42)\n"
        "main() uses io:\n"
        " print_u(foo(41))\n"
    )
    c_plain = td / "plain.c"
    c_dbg = td / "dbg.c"
    assert run([qq, "build", "-t", "c11", "-o", str(c_plain), str(p)]).returncode == 0
    assert run([qq, "build", "-t", "c11", "-g", "-o", str(c_dbg), str(p)]).returncode == 0
    assert "#line " not in c_plain.read_text()
    dbg_txt = c_dbg.read_text()
    assert '"std/math.qq"' in dbg_txt, dbg_txt
    assert f'#line 1 "{p}"' in dbg_txt, dbg_txt
    assert f'#line 2 "{p}"' in dbg_txt, dbg_txt
    assert f'#line 3 "{p}"' in dbg_txt, dbg_txt

    # A breakpoint inside a constant-foldable call needs the unoptimized body.
    b1 = td / "nat_g1"
    b2 = td / "nat_g2"
    r1 = run([qq, "build", "-t", "native", "-g", "-O0", "-o", str(b1), str(p)])
    # Relocate the SDK with its private dependencies.
    sdk = td / "renamed-sdk"
    shutil.copytree(ROOT / "std", sdk, symlinks=True)
    r2 = subprocess.run([qq, "build", "-t", "native", "-g", "-O0", "-o", str(b2), str(p)], cwd=ROOT,
                        env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, text=True)
    assert r1.returncode == 0 and r2.returncode == 0, r1.stderr + r2.stderr
    out = run([str(b1)])
    assert out.returncode == 0 and out.stdout.strip() == "42", out
    assert sha256(b1) == sha256(b2), "native -g binary not deterministic"
    if sys.platform == "darwin":
        first = check_dsym(b1, "dbg.qq")
        assert check_dsym(b2, "math.qq") == first
        note = Path(f"{b2}.dSYM") / "keep"
        note.write_text("unrelated")
        replacement = td / "replacement.qq"
        replacement.write_text("main() uint: 17\n")
        alias = p.parent / ".." / b2.name
        rebuilt = run([qq, "build", "-g", "-O0", "-t", "native", "-o", str(alias), str(replacement)])
        assert rebuilt.returncode == 0 and note.read_text() == "unrelated", rebuilt
        assert check_dsym(b2, replacement.name) != first and run([str(b2)]).returncode == 17
    elif shutil.which("readelf"):
        sec = run(["readelf", "-S", str(b1)])
        assert ".debug_info" in sec.stdout and ".debug_line" in sec.stdout, sec.stdout
        lines = run(["readelf", "--debug-dump=rawline", str(b2)])
        assert "math.qq" in lines.stdout and str(sdk) not in lines.stdout, lines.stdout
    if shutil.which("strings"):
        st = run(["strings", str(b1)])
        assert "/qq_link." not in st.stdout, "temp staging dir leaked into native -g binary"
    if shutil.which("gdb"):
        g = run(["gdb", "-batch", "-ex", f"break {p.name}:1", "-ex", "run", "-ex", "bt", str(b1)])
        assert g.returncode == 0 and f"{p}:1" in g.stdout and f"{p}:3" in g.stdout, g.stdout + g.stderr



def test_elf_sdk_collision(qq: str, td: Path, target: str):
    if not all(shutil.which(tool) for tool in ("addr2line", "nm")):
        return
    project = (td / "sdk-collision").resolve()
    local = project / "std/fs.qq"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text('import std/fs as sdk\nmain() uses io:\n print_u(sdk.path_kind("std/fs.qq") as uint)\n')
    sdk = (ROOT / "std/fs.qq").resolve()
    exe = project / target
    relative = None
    for entry in ("std/fs.qq", local):
        build = run([qq, "build", "-t", target, "--profile", "-o", exe, entry], cwd=project)
        assert build.returncode == 0, build.stderr
        data = exe.read_bytes()
        if relative is not None:
            assert data == relative, target
        relative = data
        symbols = run(["nm", "-n", exe], cwd=project)
        assert symbols.returncode == 0, symbols.stderr
        pcs = {row[2]: row[0] for line in symbols.stdout.splitlines() if len(row := line.split()) == 3}
        found = run(["addr2line", "-e", exe, pcs["main"], pcs["std_fs.path_kind"]], cwd=project)
        assert found.returncode == 0, found.stderr
        paths = [project / line.rsplit(":", 1)[0] for line in found.stdout.splitlines()]
        assert [path.resolve() for path in paths] == [local.resolve(), sdk], (target, entry, found.stdout)

    if target == "x86_64-linux" and shutil.which("gdb"):
        shown = run(["gdb", "-nx", "-batch", "-iex", "set auto-load off", exe,
                     "-ex", f"set substitute-path std {sdk.parent}",
                     "-ex", f"list *0x{pcs['main']}", "-ex", f"list *0x{pcs['std_fs.path_kind']}"], cwd=project)
        assert shown.returncode == 0, shown
        assert "import std/fs as sdk" in shown.stdout and "path_kind(path str)" in shown.stdout, shown


def test_elf_relative_sdk(qq: str, td: Path, target: str):
    if not all(shutil.which(tool) for tool in ("addr2line", "nm")):
        return
    project = (td / "sdk-relative").resolve()
    local = project / "std/fs.qq"
    local.parent.mkdir(parents=True, exist_ok=True)
    local.write_text("mark_local(n uint) uint: n+1\n")
    entry = project / "main.qq"
    entry.write_text('import "./std/fs" as local\nimport debug_sdk_bridge as bridge\n'
                     'main() uint uses io: local.mark_local(args_len())+bridge.mark(args_len())\n')
    build = project / "build"
    sdk = build / "vendor/sdk"
    sdk.mkdir(parents=True, exist_ok=True)
    (sdk / "fs.qq").write_text("mark_sdk(n uint) uint: n+2\n")
    (sdk / "debug_sdk_bridge.qq").write_text('import std/fs as sdk\nmark(n uint) uint: sdk.mark_sdk(n)\n')
    exe = build / target
    result = subprocess.run([qq, "build", "-t", target, "--profile", "-o", exe, entry], cwd=build,
                            env=os.environ | {"QQ_STD": "vendor/sdk"}, capture_output=True, text=True)
    assert result.returncode == 0, result.stderr
    symbols = run(["nm", "-n", exe], cwd=project)
    assert symbols.returncode == 0, symbols.stderr
    pcs = {row[2]: row[0] for line in symbols.stdout.splitlines() if len(row := line.split()) == 3}
    found = run(["addr2line", "-e", exe, pcs["fs.mark_local"], pcs["std_fs.mark_sdk"]], cwd=project)
    assert found.returncode == 0, found.stderr
    paths = [project / line.rsplit(":", 1)[0] for line in found.stdout.splitlines()]
    assert [path.resolve() for path in paths] == [local, sdk / "fs.qq"], (target, found.stdout)


def test_elf_symtab(qq: str, td: Path, target: str):
    p = td / "sym.qq"
    p.write_text(
        "foo(x uint) uint:\n"
        " assert(x > 0)\n"
        " x + 1\n"
        "twin(x uint) uint:\n"
        " assert(x > 0)\n"
        " x + 1\n"
        "main() uses io: print_u(foo(twin(40)))\n"
    )
    plain, g1 = build_elf_pair(qq, p, target)
    data = g1.read_bytes()
    assert b".symtab\0" not in plain.read_bytes() and b".symtab\0" in data and b".strtab\0" in data, target
    runner = direct_runner(target, ROOT)
    if runner is not None:
        out = run([*runner, str(g1)])
        assert out.returncode == 0 and out.stdout.strip() == "42", out
    if shutil.which("nm"):
        nm_g = run(["nm", "-n", str(g1)])
        assert nm_g.returncode == 0, nm_g.stderr
        for sym in (" T foo", " T twin", " T main", " T _start"):
            assert sym in nm_g.stdout, f"missing {sym!r} in nm output:\n{nm_g.stdout}"
    if shutil.which("readelf"):
        re_s = run(["readelf", "-Ws", str(g1)])
        assert re_s.returncode == 0 and ".symtab" in re_s.stdout, re_s.stdout
        rows = [line.split() for line in re_s.stdout.splitlines() if " FUNC " in line]
        funcs = {r[-1]: (int(r[1], 16), int(r[2])) for r in rows}
        assert funcs["_start"][0] == int.from_bytes(data[24:32], "little"), funcs
        for name, following in (("foo", "twin"), ("twin", "main"), ("main", "_start")):
            addr, size = funcs[name]
            assert size > 0 and addr + size <= funcs[following][0], funcs


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--qq", default=str(ROOT / "bin/qq"))
    args = ap.parse_args()
    if not __debug__:
        ap.error("receipt checks require Python assertions")
    with tempfile.TemporaryDirectory(prefix="qq_dbg_") as d:
        td = Path(d)
        test_trap_backtraces(args.qq, td)
        test_interp_division_sites(args.qq, td)
        print("PASS: trap backtraces (nested frames, bounds operands, division and truncation)")
        runner = direct_runner("x86_64-linux", ROOT)
        if runner is not None:
            test_x64_oom_sites(args.qq, td, runner)
            print("PASS: x86_64-linux allocator call sites, recursion and global initialization")
        if runner == () and Path("/proc/self/status").is_file():
            test_x64_oom_mmap(args.qq, td)
            print("PASS: x86_64-linux mmap failures in realloc and a worker")
        test_c11_and_native_debuginfo(args.qq, td)
        print("PASS: C11 #line + native -g DWARF (.debug_info, gdb, deterministic)")
        for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
            test_elf_symtab(args.qq, td, target)
            test_elf_sdk_collision(args.qq, td, target)
            test_elf_relative_sdk(args.qq, td, target)
            print(f"PASS: {target} -g ELF64 function symbols and verified --debug parity")


if __name__ == "__main__":
    main()
