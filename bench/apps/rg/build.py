"""Build equivalent search programs and record the inputs and executables."""
import os
import shutil
import subprocess
import sys
import time
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
BENCH = str(ROOT / "bench")
if BENCH not in sys.path:
    sys.path.append(BENCH)
from apps.flagship import (APPS, build_qq, cargo_release, compile_one, digest, go_release_env, source_revision,
                           source_sizes, source_snapshot)
from measure import require_tools, run
from checks import BYTE, REPO

SOURCES = {
    "qq": list(APPS["rg"]), "c": ["search.c"], "rust": ["rust/search.rs"],
    "go": ["go/search.go"], "zig": ["search.zig"], "blood": ["blood/main.blood"],
}
MANIFESTS = ["rust/Cargo.toml", "rust/Cargo.lock", "blood/package.blood", "blood/package.lock"]
TESTS = ["fixtures.py", "checks.py"]
DRIVER = ["build.py", "run.py", "sample.c", "../sibling_counters.h", "../flagship.py", "../runtime.py",
          "../../measure.py", "../../agent_cost/compare_langs.py", "isolation.py", "search_rounds.py", *TESTS]


def source_files(vs_rg):
    return {"qq": SOURCES["qq"]} if vs_rg else SOURCES


def snapshot(vs_rg=False):
    return source_snapshot(HERE, DRIVER, [] if vs_rg else MANIFESTS, source_files(vs_rg))


def compile_zig(work, header, lib):
    translated = work / "pcre2.zig"
    translate = ["zig", "translate-c", "-lc", "-DPCRE2_CODE_UNIT_WIDTH=8", str(header)]
    start = time.monotonic_ns()
    with translated.open("xb") as f:
        subprocess.run(translate, cwd=work, stdout=f, check=True)
    elapsed = time.monotonic_ns() - start
    exe = work / "zig-search"
    args = ["zig", "build-exe", "-O", "fast", "-lc", lib, "--dep", "pcre2",
            f"-Mroot={HERE / 'search.zig'}", f"-Mpcre2={translated}", f"-femit-bin={exe}"]
    result = compile_one(work, "zig", args, work, exe)
    result["compile_ns"] += elapsed
    result.update(translate_ns=elapsed, translate_argv=translate, binding_sha256=digest(translated))
    return result


def build_all(work, qq, header):
    header = header.resolve(strict=True)
    lib = Path(run(["clang", "-print-file-name=libpcre2-8.so.0"]).stdout.strip()).resolve(strict=True)
    copies = MANIFESTS + [f for k in ("rust", "blood") for f in SOURCES[k]]
    for file in copies:
        out = work / file
        out.parent.mkdir(exist_ok=True)
        shutil.copyfile(HERE / file, out)
    os.environ.update(CARGO_INCREMENTAL="0", RUSTC_WRAPPER="", BLOOD_JOBS="2",
                      ZIG_LOCAL_CACHE_DIR=str(work / "zig-local"), ZIG_GLOBAL_CACHE_DIR=str(work / "zig-global"))
    run(["cargo", "fetch", "--locked"], cwd=work / "rust")
    blood = ["blood", "--db", work / "blood-db"]
    blood_dir = work / "blood"
    lock = blood_dir / "package.lock"
    locked = lock.read_bytes()
    run([blood[0], "pkg", "fetch"], cwd=blood_dir)
    if lock.read_bytes() != locked:
        raise ValueError("Blood package fetch changed package.lock")
    run([*blood, "check"], cwd=blood_dir)
    programs, receipt, safety = build_qq(work, qq, HERE / "search.qq")
    c = ["clang", "-std=c17", "-pthread", "-O3", "-DNDEBUG", "-flto=thin", "-fuse-ld=lld",
         "-I", header.parent, HERE / "search.c", lib]
    programs["c"] = compile_one(work, "c", c, work)
    rust = cargo_release(work / "rust/Cargo.toml", work / "target")
    programs["rust"] = compile_one(work, "rust", rust, work / "rust", work / "target/release/search")
    go = ["go", "build", "-trimpath", "-buildvcs=false", "-p", "2", "-o", work / "go-search",
          HERE / "go/search.go"]
    go_env, profile = go_release_env(dict(os.environ, GOCACHE=str(work / "gocache"), GOMAXPROCS="2"))
    programs["go"] = dict(compile_one(work, "go", go, work, work / "go-search", env=go_env), **profile)
    programs["zig"] = compile_zig(work, header, lib)
    args = [blood[0], "--frozen", *blood[1:], "build", "--release", "--opt", "3"]
    programs["blood"] = compile_one(work, "blood", args, blood_dir)
    deps = dict(header_sha256=digest(header), pcre2=dict(path=str(lib), sha256=digest(lib)))
    return programs, receipt, safety, copies, deps


def install_rg(work, programs):
    require_tools("rg")
    upstream = Path(shutil.which("rg")).resolve()
    installed = work / "bin/rg"
    shutil.copy2(upstream, installed)
    programs["rg"] = dict(source="installed", path=str(upstream), sha256=digest(installed),
                          bytes=installed.stat().st_size)
    return installed


def verify_executables(work, programs):
    seen = {}
    for name, row in programs.items():
        exe = work / "bin" / name
        source = "installed" if name == "rg" else name
        if not isinstance(row, dict) or row.get("source") != source:
            raise ValueError(f"Invalid source for {name}")
        size = row.get("bytes")
        if type(size) is not int or size <= 0 or size != exe.stat().st_size or digest(exe) != row.get("sha256"):
            raise ValueError(f"Executable changed for {name}")
        previous = seen.setdefault(row["sha256"], name)
        if previous != name:
            raise ValueError(f"{previous} and {name} use the same executable")


def build(work, qq, header, vs_rg=False):
    tools = ["clang", "strip"]
    if not vs_rg:
        tools += ["ld.lld", "rustc", "cargo", "go", "zig", "blood"]
    require_tools(qq, *tools, "rg", "node")
    revision = source_revision()
    hashes = snapshot(vs_rg)
    compiler_hash = digest(qq)
    go_env, _ = go_release_env()
    versions = {tool: run([tool, "version" if tool in ("go", "zig") else "--version"],
                          cwd=work, env=go_env if tool == "go" else None).stdout.strip() for tool in tools}
    versions["qq"] = run([qq, "--version"], cwd=work).stdout.strip()
    if vs_rg:
        programs, receipt, safety = build_qq(work, qq, HERE / "search.qq")
        copies, deps = [], {}
    else:
        programs, receipt, safety, copies, deps = build_all(work, qq, header)
    saved_rg = install_rg(work, programs)
    versions["rg"] = run([saved_rg, "--version"], cwd=work).stdout.strip()
    run(["clang", "-std=c17", "-O2", "-static", "-s", HERE / "sample.c", "-o", work / "sample"])
    sizes = source_sizes(qq, HERE, source_files(vs_rg), TESTS)
    if digest(qq) != compiler_hash or snapshot(vs_rg) != hashes or any(digest(work / f) != hashes[f] for f in copies):
        raise ValueError("Compiler or sources changed during the build")
    if tuple(programs) != (REPO if vs_rg else BYTE):
        raise ValueError("Incomplete build")
    verify_executables(work, programs)
    return dict(base_revision=revision, python=sys.version, vs_rg=vs_rg,
                tools=versions, sources=hashes, qq_sha256=compiler_hash, sizes=sizes, programs=programs,
                receipt=receipt, safety=safety, build_cpus=sorted(os.sched_getaffinity(0)),
                launcher_sha256=digest(work / "sample"), **deps)
