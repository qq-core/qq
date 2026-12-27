"""Build the selected hash programs and record the inputs used by each one."""
import json
import os
import platform
import re
import shlex
import shutil
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path

from hash_report import digest

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
sys.path.insert(0, str(REPO / "bench"))
from apps.flagship import cargo_release, cargo_release_env

ROOT_CHECKS = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks", "disproved")
GRAPH_COUNTS = ("reachable_trust_count", "reachable_extern_count")


def qq_command(compiler, repo, work):
    return [str(compiler), "build", "--release", str(repo / "bench/apps/hash/hash.qq"),
            "--receipt", str(work / "qq.json"), "-o", str(work / "bin/qq")]


def verify_qq_build(work, info):
    def is_count(value, expected):
        return type(value) is int and value == expected

    program = info["binaries"]["qq"]
    expected = qq_command("$QQ_BIN", Path("$REPO"), Path("$WORK"))
    if program.get("command") != shlex.join(expected):
        raise ValueError("expected qq build --release, run prepare again")
    path = work / "qq.json"
    raw = path.read_bytes() if path.is_file() else b""
    if not raw or sha256(raw).hexdigest() != program.get("receipt_sha256"):
        raise ValueError("missing or changed qq build receipt")
    proof = json.loads(raw)
    size = (work / "bin/qq").stat().st_size
    if (not is_count(proof["schema"], 1) or proof["target"] != "native"
            or proof["release"] is not True or "qq " + proof["compiler"] != info["qq_compiler"]["version"]
            or not re.fullmatch("[0-9a-f]{64}", proof["source_sha256"])
            or proof["artifact_sha256"] != program["sha256"] or not is_count(proof["artifact_bytes"], size)
            or not is_count(program["bytes"], size)):
        raise ValueError("qq build does not match its receipt")
    safety = info.get("qq_safety", {})
    if (any(not is_count(safety.get(k), 0) for k in ROOT_CHECKS)
            or any(type(proof[k]) is not int or proof[k] < 0 or not is_count(safety.get(k), proof[k])
                   for k in GRAPH_COUNTS)):
        raise ValueError("invalid qq safety counts")


def source_snapshot():
    names = ("hash.qq", "hash.c", "hash.go", "rust/hash.rs", "rust/Cargo.toml", "rust/Cargo.lock",
             "hash.zig", "hash.blood", "package.blood", "fixtures.py", "run.py", "hash_report.py",
             "hash_build.py", "timer.c", "README.md")
    paths = [HERE / name for name in names] + sorted((REPO / "std").rglob("*.qq"))
    paths.extend(REPO / "bench" / name for name in ("apps/flagship.py", "measure.py", "agent_cost/compare_langs.py"))
    return {str(path.relative_to(REPO)): digest(path) for path in paths}


def source_tokens(qq, programs):
    for directory in (None, os.environ.get("QQ_TIKTOKEN_PATH")):
        if directory:
            root = Path(directory)
            if root.name == "tiktoken" and not (root / "tiktoken").is_dir():
                root = root.parent
            sys.path.insert(0, str(root))
        try:
            import tiktoken
            if hasattr(tiktoken, "get_encoding"):
                break
        except ImportError:
            pass
        sys.modules.pop("tiktoken", None)
    else:
        raise RuntimeError("install tiktoken or set QQ_TIKTOKEN_PATH for o200k_base counts")
    encoding = tiktoken.get_encoding("o200k_base")
    files = {"qq": (HERE / "hash.qq",),
             "c": (HERE / "hash.c",), "go": (HERE / "hash.go",),
             "rust": (HERE / "rust/hash.rs",), "zig-fast": (HERE / "hash.zig",),
             "zig-safe": (HERE / "hash.zig",), "blood": (HERE / "hash.blood",)}
    counts = {name: sum(len(encoding.encode(path.read_text())) for path in paths)
              for name, paths in files.items() if name in programs}
    pretty = execute([qq, "fmt", "--pretty", HERE / "hash.qq"])
    return {"prod_o200k": counts,
            "qq_pretty_prod_o200k": len(encoding.encode(pretty)),
            "tokenizer_version": getattr(tiktoken, "__version__", "unknown")}


def execute(args, cwd=None, timeout=300, env=None):
    done = subprocess.run([str(a) for a in args], cwd=cwd, env=env, capture_output=True,
                          text=True, timeout=timeout)
    if done.returncode:
        message = (f"command failed ({done.returncode}): {shlex.join(map(str, args))}\n"
                   f"{done.stderr[-4000:]}\n{done.stdout[-1000:]}")
        raise RuntimeError(message)
    return done.stdout


def online_cpus():
    # A build can run in a different Linux affinity mask from the measurement.
    rows = Path("/proc/cpuinfo").read_text().splitlines()
    return sorted(int(line.partition(":")[2]) for line in rows if line.partition(":")[0].strip() == "processor")


def host_info(programs):
    versions = {"python": sys.version.splitlines()[0]}
    tools = {}
    needed = {"clang", "strip"}
    for program in programs:
        needed.update({"c": ["openssl"], "rust": ["rustc", "cargo"]}.get(program, [program.split("-")[0]]))
    for name, command in (("clang", ["clang", "--version"]), ("go", ["go", "version"]),
                          ("rustc", ["rustc", "--version"]), ("cargo", ["cargo", "--version"]),
                          ("zig", ["zig", "version"]),
                          ("blood", ["blood", "-V"]), ("openssl", ["openssl", "version"]),
                          ("strip", ["strip", "--version"])):
        if name not in needed:
            continue
        try:
            versions[name] = execute(command, timeout=10).splitlines()[0]
        except (OSError, RuntimeError, subprocess.TimeoutExpired):
            versions[name] = "unavailable"
        path = shutil.which(name)
        if path:
            resolved = Path(path).resolve()
            tools[name] = {"name": resolved.name, "sha256": digest(resolved)}
    try:
        cpu_model = next(line.split(":", 1)[1].strip() for line in Path("/proc/cpuinfo").read_text().splitlines()
                         if line.startswith("model name"))
    except (OSError, StopIteration):
        cpu_model = "unavailable"
    return {"system": platform.platform(), "machine": platform.machine(),
            "processor": platform.processor(), "cpu_model": cpu_model,
            "versions": versions, "tools": tools}


def runtime_libraries(binary):
    done = subprocess.run(["ldd", str(binary)], capture_output=True, text=True, timeout=20)
    output = done.stdout + done.stderr
    if done.returncode and "not a dynamic executable" in output:
        return {}
    if done.returncode:
        raise RuntimeError(f"ldd failed for {binary}: {output[-2000:]}")
    libraries = {}
    for line in output.splitlines():
        fields = line.split()
        if not fields:
            continue
        if "=>" in fields:
            index = fields.index("=>")
            if index + 1 >= len(fields) or not fields[index + 1].startswith("/"):
                continue
            name, path_text = fields[0], fields[index + 1]
        elif fields[0].startswith("/"):
            path_text = fields[0]
            name = Path(path_text).name
        else:
            continue
        path = Path(path_text).resolve()
        if path.is_file():
            libraries[name] = {"sha256": digest(path), "bytes": path.stat().st_size}
    return libraries


def build_all(work, qq, programs):
    out = work / "bin"
    out.mkdir(parents=True)
    env = os.environ.copy()
    env["QQ_STD"] = str(REPO / "std")
    env["QQ_CACHE"] = str(work / "cache" / "qq")
    env["GOCACHE"] = str(work / "cache" / "go")
    env["GOMAXPROCS"] = "2"
    env["ZIG_LOCAL_CACHE_DIR"] = str(work / "cache" / "zig")
    env["ZIG_GLOBAL_CACHE_DIR"] = str(work / "cache" / "zig-global")
    manifest = HERE / "rust/Cargo.toml"
    target = work / "cache" / "rust"
    commands = {
        "qq": qq_command(qq, REPO, work),
        "c": ["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O3", "-march=native",
              HERE / "hash.c", "-l:libcrypto.so.3", "-lz", "-pthread", "-o", out / "c"],
        "go": ["go", "build", "-p", "2", "-trimpath", "-o", out / "go", HERE / "hash.go"],
        "zig-fast": ["zig", "build-exe", "-j2", "-O", "fast", "-mcpu", "native",
                     f"-femit-bin={out / 'zig-fast'}", HERE / "hash.zig"],
        "zig-safe": ["zig", "build-exe", "-j2", "-O", "safe", "-mcpu", "native",
                     f"-femit-bin={out / 'zig-safe'}", HERE / "hash.zig"],
        "blood": ["blood", "--db", work / "cache" / "blood", "--no-color", "build",
                  "--release", "-o", out / "blood"],
    }
    if "rust" in programs:
        rust_env, profile = cargo_release_env(env)
        execute(["cargo", "fetch", "--locked", "--manifest-path", manifest], env=rust_env)
        commands["rust"] = [*cargo_release(manifest, target), "--config", 'build.rustflags=["-C", "target-cpu=native"]']
    metadata = {}
    for name in programs:
        cmd = commands[name]
        start = time.perf_counter_ns()
        execute(cmd, cwd=HERE, timeout=600, env=rust_env if name == "rust" else env)
        build_ns = time.perf_counter_ns() - start
        if name == "rust":
            shutil.copy2(target / "release/qhash", out / name)
        stripped = out / "stripped" / name
        stripped.parent.mkdir(exist_ok=True)
        execute(["strip", "--strip-all", "-o", stripped, out / name])
        portable = ["$QQ_BIN" if str(arg) == str(qq) else
                    str(arg).replace(f"{work}/", "$WORK/").replace(f"{REPO}/", "$REPO/") for arg in cmd]
        metadata[name] = {"command": shlex.join(portable), "build_ns": build_ns,
                          "sha256": digest(out / name), "bytes": (out / name).stat().st_size,
                          "stripped_sha256": digest(stripped), "stripped_bytes": stripped.stat().st_size,
                          "runtime_libraries": runtime_libraries(out / name)}
        if name == "qq":
            metadata[name]["receipt_sha256"] = digest(work / "qq.json")
        if name == "rust":
            metadata[name].update(profile)
        print(f"built {name} {(metadata[name]['build_ns'] / 1e6):.1f} ms", flush=True)
    execute(["clang", "-std=c11", "-O2", HERE / "timer.c", "-o", work / "timer"])
    return metadata
