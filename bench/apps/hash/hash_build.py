"""Build the selected hash programs and record the inputs used by each one."""
import json
import mmap
import os
import platform
import shlex
import shutil
import subprocess
import sys
import time
from hashlib import sha256
from pathlib import Path
from typing import NamedTuple

from hash_report import digest, parse_record

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
from agent_cost import compare_langs
from apps.driver_inputs import SHARED
from apps.flagship import APPS, cargo_release, cargo_release_env, go_release_env, linked_libraries, token_inputs
from apps.hash.fixtures import tree_entries
from apps.release import check_release_receipt
from apps.runtime import settings_fingerprint

ROOT_CHECKS = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks", "disproved")
GRAPH_COUNTS = ("reachable_trust_count", "reachable_extern_count")
OPENSSL_VARIABLES = ("OPENSSL_armcap", "OPENSSL_ia32cap", "OPENSSL_CONF", "OPENSSL_CONF_INCLUDE", "OPENSSL_MODULES")
GO_RUNTIME_VARIABLES = ("GODEBUG", "GOGC", "GOMEMLIMIT")
GO_DRIVER = Path("$GOROOT/bin/go")


class GoDriver(NamedTuple):
    path: Path
    version: str
    sha256: str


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
    proof = parse_record(raw)
    host = info.get("host")
    if not isinstance(host, dict) or any(not isinstance(host.get(k), str) or not host[k] for k in ("os", "machine")):
        raise ValueError("invalid qq build host")
    check_release_receipt(proof, work / "bin/qq", host=(host["os"], host["machine"]))
    if ("qq " + proof["compiler"] != info["qq_compiler"]["version"]
            or proof["artifact_sha256"] != program["sha256"]
            or not is_count(program["bytes"], proof["artifact_bytes"])):
        raise ValueError("qq build does not match its receipt")
    safety = info.get("qq_safety", {})
    if (any(not is_count(safety.get(k), 0) for k in ROOT_CHECKS)
            or any(not is_count(safety.get(k), proof[k]) for k in GRAPH_COUNTS)):
        raise ValueError("invalid qq safety counts")


def source_snapshot():
    names = (*APPS["hash"], "hash.c", "hash.go", "rust/hash.rs", "rust/Cargo.toml", "rust/Cargo.lock",
             "hash.zig", "hash.blood", "package.blood", "fixtures.py", "run.py", "hash_report.py",
             "hash_build.py", "hash_references.py", "hash_isolation.py", "hash_schedule.py", "timer.c", "README.md")
    paths = [HERE / name for name in names]
    paths.extend(sorted(path for _, path, _ in tree_entries(REPO / "std") if path.match("*.qq")))
    inputs = (*SHARED.values(), "apps/runtime.py", "apps/sibling_counters.h", "apps/rg/isolation.py",
              "apps/rg/fixtures.py", "apps/interleave.py")
    paths.extend(REPO / "bench" / name for name in inputs)
    return {str(path.relative_to(REPO)): digest(path) for path in paths}


def o200k_counts(sources):
    directory = compare_langs.resolve_tiktoken()
    if directory:
        manifest = Path(directory) / "package.json"
        package = parse_record(manifest.read_bytes()) if manifest.is_file() else {}
        if package.get("name") == "js-tiktoken":
            tokens = compare_langs.tokenize_batch(sources)
            if tokens:
                return {key: row["o200k"] for key, row in tokens.items()}, f"js-tiktoken {package['version']}"

    # Python installations may specify either the package or its parent.
    root = Path(directory) if directory else None
    if root and root.name == "tiktoken" and not (root / "tiktoken").is_dir():
        root = root.parent
    add_path = root and (root / "tiktoken").is_dir()
    if add_path:
        sys.path.insert(0, str(root))
    try:
        import tiktoken
        encoding = tiktoken.get_encoding("o200k_base")
    except (ImportError, AttributeError) as error:
        raise RuntimeError("Install tiktoken or set QQ_TIKTOKEN_PATH to the js-tiktoken package directory") from error
    finally:
        if add_path:
            sys.path.pop(0)
    counts = {key: len(encoding.encode_ordinary(text)) for key, text in sources.items()}
    return counts, getattr(tiktoken, "__version__", "unknown")


def source_tokens(qq, programs):
    files = {"qq": APPS["hash"], "c": ("hash.c",), "go": ("hash.go",), "rust": ("rust/hash.rs",),
             "zig-fast": ("hash.zig",), "zig-safe": ("hash.zig",), "blood": ("hash.blood",)}
    sources, _ = token_inputs(qq, HERE, {name: files[name] for name in programs})
    counts, version = o200k_counts(sources)
    prod = {name: sum(counts[p] for p in files[name]) for name in programs}
    tests = dict.fromkeys(programs, 0)
    tests["qq"] = sum(counts[f"tests/{p}"] for p in files["qq"])
    pretty = sum(counts[f"pretty/{p}"] for p in files["qq"])
    return {"prod_o200k": prod, "test_o200k": tests, "qq_pretty_prod_o200k": pretty, "tokenizer_version": version}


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


def go_toolchain():
    child, _ = go_release_env()
    selected = json.loads(execute(["go", "env", "-json", "GOROOT", "GOVERSION"], cwd=HERE, timeout=10, env=child))
    root = Path(selected["GOROOT"])
    if not root.is_absolute():
        raise ValueError("Go did not identify its selected toolchain")
    path = root.resolve(strict=True) / "bin/go"
    expected = digest(path)
    child, _ = reference_environment("go", child, go=path)
    version = execute([path, "version"], cwd=HERE, timeout=10, env=child).strip()
    reported, _, target = version.rpartition(" ")
    if not target or reported != f'go version {selected["GOVERSION"]}':
        raise ValueError("Go toolchain version changed")
    driver = GoDriver(path, version, expected)
    check_go_driver(driver)
    return driver


def check_go_driver(go):
    if digest(go.path) != go.sha256:
        raise ValueError("Go toolchain changed during preparation")


def host_info(programs, *, built=None, go=None):
    variables = (*OPENSSL_VARIABLES, *GO_RUNTIME_VARIABLES) if "go" in programs else OPENSSL_VARIABLES
    settings = settings_fingerprint(extra_variables=variables)
    versions = {"python": sys.version.splitlines()[0]}
    tools = {}
    needed = {"clang", "strip"}
    built = programs if built is None else built
    for program in built:
        needed.update({"c": ["openssl"], "rust": ["rustc", "cargo"]}.get(program, [program.split("-")[0]]))
    if "go" in needed:
        go = go if go is not None else go_toolchain()
        check_go_driver(go)
        versions["go"] = go.version
        tools["go"] = {"name": go.path.name, "sha256": go.sha256}
    for name, command in (("clang", ["clang", "--version"]),
                          ("rustc", ["rustc", "--version"]), ("cargo", ["cargo", "--version"]),
                          ("zig", ["zig", "version"]),
                          ("blood", ["blood", "-V"]), ("openssl", ["openssl", "version"]),
                          ("strip", ["strip", "--version"])):
        if name not in needed:
            continue
        try:
            version = execute(command, timeout=10)
            versions[name] = version.splitlines()[0]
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
    return {"system": platform.platform(), "os": platform.system(), "machine": platform.machine(),
            "processor": platform.processor(), "cpu_model": cpu_model, "pagesize": mmap.PAGESIZE,
            "versions": versions, "tools": tools, "runtime_settings_sha256": settings}


def runtime_libraries(binary, *, cwd):
    return {lib["name"]: {key: lib[key] for key in ("sha256", "bytes")}
            for lib in linked_libraries(binary, cwd=cwd)}


def reference_command(name, work, *, go=None):
    out = work / "bin"
    if name == "rust":
        return [*cargo_release(HERE / "rust/Cargo.toml", work / "cache/rust"),
                "--config", 'build.rustflags=["-C", "target-cpu=native"]']
    return {
        "c": ["clang", "-std=c11", "-Wall", "-Wextra", "-Werror", "-O3", "-march=native",
              HERE / "hash.c", "-l:libcrypto.so.3", "-lz", "-pthread", "-o", out / "c"],
        "go": ["go" if go is None else go, "build", "-p", "2", "-trimpath", "-o", out / "go", HERE / "hash.go"],
        "zig-fast": ["zig", "build-exe", "-j2", "-O", "fast", "-mcpu", "native",
                     f"-femit-bin={out / 'zig-fast'}", HERE / "hash.zig"],
        "zig-safe": ["zig", "build-exe", "-j2", "-O", "safe", "-mcpu", "native",
                     f"-femit-bin={out / 'zig-safe'}", HERE / "hash.zig"],
        "blood": ["blood", "--db", work / "cache" / "blood", "--no-color", "build",
                  "--release", "-o", out / "blood"],
    }[name]


def reference_environment(name, env, *, go=None):
    if name == "go":
        child, settings = go_release_env(env)
        if go is not None:
            child.update(GOTOOLCHAIN="local", GOROOT=str(go.parent.parent))
            settings["go_environment"].update(GOTOOLCHAIN="local", GOROOT="$GOROOT")
        return child, settings
    if name == "rust":
        return cargo_release_env(env)
    return env, {}


def portable_command(command, work, qq=None):
    return shlex.join("$QQ_BIN" if arg == qq else
                      str(arg).replace(f"{work}/", "$WORK/").replace(f"{REPO}/", "$REPO/") for arg in command)


def build_all(work, qq, programs, *, go=None):
    if ("go" in programs) != (go is not None):
        raise ValueError("fresh Go builds require a selected toolchain")
    out = work / "bin"
    out.mkdir(parents=True)
    env = dict(os.environ, QQ_STD=str(REPO / "std"), QQ_CACHE=str(work / "cache/qq"),
               GOCACHE=str(work / "cache/go"), GOMAXPROCS="2", ZIG_LOCAL_CACHE_DIR=str(work / "cache/zig"),
               ZIG_GLOBAL_CACHE_DIR=str(work / "cache/zig-global"))
    if "rust" in programs:
        rust_env, _ = reference_environment("rust", env)
        execute(["cargo", "fetch", "--locked", "--manifest-path", HERE / "rust/Cargo.toml"], env=rust_env)
    metadata = {}
    for name in programs:
        path = go.path if name == "go" else None
        cmd = qq_command(qq, REPO, work) if name == "qq" else reference_command(name, work, go=path)
        child, profile = reference_environment(name, env, go=path)
        if path is not None:
            check_go_driver(go)
        start = time.perf_counter_ns()
        execute(cmd, cwd=HERE, timeout=600, env=child)
        build_ns = time.perf_counter_ns() - start
        if path is not None:
            check_go_driver(go)
        if name == "rust":
            shutil.copy2(work / "cache/rust/release/qhash", out / name)
        stripped = out / "stripped" / name
        stripped.parent.mkdir(exist_ok=True)
        execute(["strip", "--strip-all", "-o", stripped, out / name])
        recorded = [GO_DRIVER, *cmd[1:]] if path is not None else cmd
        metadata[name] = {"command": portable_command(recorded, work, str(qq)), "build_ns": build_ns,
                          "sha256": digest(out / name), "bytes": (out / name).stat().st_size,
                          "stripped_sha256": digest(stripped), "stripped_bytes": stripped.stat().st_size,
                          "runtime_libraries": runtime_libraries(out / name, cwd=work), **profile}
        if name == "qq":
            metadata[name]["receipt_sha256"] = digest(work / "qq.json")
        print(f"built {name} {(metadata[name]['build_ns'] / 1e6):.1f} ms", flush=True)
    execute(["clang", "-std=c11", "-O2", HERE / "timer.c", "-o", work / "timer"])
    return metadata
