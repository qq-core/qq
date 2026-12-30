"""Build isolated Linux qq-http binaries and record their exact source inputs."""

import argparse
from hashlib import sha256
import json
import os
from pathlib import Path
import platform
import shutil
import subprocess as sp
import sys
import time

from check import is_sha256, require

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "bench"))
from agent_cost.compare_langs import tokenize_batch
from apps.flagship import cargo_release, cargo_release_env, check_qq as check_app
from apps.flagship import identity_json, parse_build_json, source_revision
from apps.http.qq_release import build_host, release_args
from apps.release import check_release_receipt

LABEL = {
    "qq": "qq",
    "hyper": "Rust hyper + Tokio",
    "nethttp": "Go net/http",
    "fasthttp": "Go fasthttp",
    "c": "C libevent + Jansson",
    "blood": "Blood http",
}
GO = ("nethttp", "fasthttp")
GO_BUILD_ENV = {"GOENV": "off", "GOFLAGS": "", "GOWORK": "off"}
GO_PINNED_ENV = dict(GO_BUILD_ENV, GOTOOLCHAIN="local")
REFERENCE_MANIFEST = "reference-build.json"
REFERENCE_TOOLS = {"hyper": ("rustc", "cargo"), "nethttp": ("go",), "fasthttp": ("go",),
                   "c": ("clang", "archives"), "blood": ("blood",)}


def digest(path):
    return sha256(Path(path).read_bytes()).hexdigest()


def fingerprints(paths, base=HERE):
    return {name: digest(base / name) for name in paths}


def inputs(name):
    if name == "qq":
        return ["http.qq"], []
    if name in GO:
        handler = "http" if name == "nethttp" else "fast"
        return ["go/usage.go", f"go/{handler}.go"], ["go/go.mod", "go/go.sum"]
    if name == "hyper":
        return ["rust/src/main.rs"], ["rust/Cargo.toml", "rust/Cargo.lock"]
    if name == "blood":
        return ["blood/src/main.blood"], ["blood/package.blood", "blood/package.lock"]
    require(name == "c", name)
    return ["http.c"], []


def check_qq(qq, seed):
    src = HERE / "http.qq"
    safety = check_app(qq, src)
    if seed:
        sp.run([seed, "check", "--dead", src], check=True)
    counts = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "ownership_errors", "possible_leaks",
              "disproved", "reachable_trust_count", "reachable_extern_count")
    return {key: safety[key] for key in counts}


def token_counts(qq, names):
    paths = {p for name in names for p in inputs(name)[0]} | {"check.py"}
    texts = {p: (HERE / p).read_text() for p in sorted(paths)}
    if "http.qq" in texts:
        texts["pretty"] = sp.check_output([qq, "fmt", "--pretty", HERE / "http.qq"], text=True)
    counts = tokenize_batch(texts)
    require(counts, "Set QQ_TIKTOKEN_PATH to the js-tiktoken package directory")
    return {k: v["o200k"] for k, v in counts.items()}


def tool(exe, flag="--version", *, cwd=None, env=None):
    path = Path(shutil.which(exe) or exe).absolute()
    version = sp.check_output([path, flag], cwd=cwd, env=env, text=True).splitlines()[0]
    return {"version": version, "sha256": digest(path)}


def go_environment(driver):
    return dict(os.environ, GOROOT=str(driver.parent.parent), **GO_PINNED_ENV)


def go_toolchain(cwd):
    chosen = sp.check_output(["go", "env", "-json", "GOROOT", "GOVERSION"], cwd=cwd,
                             env=dict(os.environ, **GO_BUILD_ENV))
    selected = json.loads(chosen)
    root = Path(selected["GOROOT"])
    require(root.is_absolute(), "Go did not identify its selected toolchain")
    driver = root.resolve() / "bin/go"
    identity = tool(driver, "version", cwd=cwd, env=go_environment(driver))
    version, _, target = identity["version"].rpartition(" ")
    require(target and version == f"go version {selected['GOVERSION']}", "Go toolchain version changed")
    return driver, identity


def display_arg(value, out, qq, prefix):
    text = str(value)
    labels = [(out, "OUT"), (qq, "QQ"), (HERE, "APP"), (ROOT, "ROOT")]
    if prefix:
        labels.append((prefix, "PREFIX"))
    for path, label in sorted(labels, key=lambda item: len(str(item[0])), reverse=True):
        text = text.replace(str(path), label)
    return text


def rust_tool(name):
    # Hash the selected compiler, including on installations using rustup shims.
    path = Path(shutil.which(name)).resolve()
    if path.name == "rustup":
        path = Path(sp.check_output(["rustup", "which", name], cwd=HERE / "rust", text=True).strip())
    return path


def archives(prefix):
    result = {}
    for name in ("libevent_pthreads", "libevent", "libjansson"):
        if prefix:
            path = prefix / "lib" / (platform.machine() + "-linux-gnu") / (name + ".a")
        else:
            path = Path(sp.check_output(["clang", "-print-file-name=" + name + ".a"], text=True).strip())
        pc = path.parent / "pkgconfig" / (name.removeprefix("lib") if name == "libjansson" else name)
        lines = pc.with_suffix(".pc").read_text().splitlines()
        version = next(s.split(":", 1)[1].strip() for s in lines if s.startswith("Version:"))
        result[name] = dict(path=path.resolve(), version=version, sha256=digest(path))
    return result


def prepare(out, name, qq, cpus, prefix, libs, *, go=None):
    dest = out / name
    cwd = HERE
    child, settings = None, {}
    if name == "qq":
        cmd = [qq, *release_args(dest)]
    elif name == "c":
        cmd = ["clang", "-std=c11", "-O3", "-pthread", "-Wall", "-Wextra", "-Werror"]
        if prefix:
            cmd += ["-I", prefix / "include"]
        cmd += ["http.c", *[entry["path"] for entry in libs.values()], "-o", dest]
    elif name in GO:
        cwd /= "go"
        require(go is not None, "Go toolchain is required")
        child = dict(go_environment(go), GOCACHE=str(out / f"cache-{name}"))
        settings = {"go_environment": GO_PINNED_ENV}
        cmd = [str(go), "build", "-p", str(len(cpus)), "-trimpath", "-mod=readonly", "-buildvcs=false"]
        if name == "fasthttp":
            cmd += ["-tags", "fasthttp"]
        cmd += ["-o", dest, "."]
    elif name == "hyper":
        cwd /= "rust"
        # Apply the same remapping to dependencies, including their embedded caller locations.
        child, settings = cargo_release_env()
        cargo_home = Path(child.get("CARGO_HOME", Path.home() / ".cargo")).resolve()
        child["CARGO_ENCODED_RUSTFLAGS"] = "\x1f".join([
            f"--remap-path-prefix={ROOT}=.", f"--remap-path-prefix={out}=./out",
            f"--remap-path-prefix={cargo_home}=./cargo",
        ])
        child["RUSTC"] = str(rust_tool("rustc"))
        cmd = cargo_release(cwd / "Cargo.toml", out / "cargo", cargo=rust_tool("cargo"), jobs=len(cpus))
    else:
        cwd = out / "blood-src"
        for filename in sum(inputs(name), []):
            p = cwd / Path(filename).relative_to("blood")
            p.parent.mkdir(parents=True, exist_ok=True)
            shutil.copyfile(HERE / filename, p)
        sp.run(["blood", "pkg", "fetch", "--offline"], cwd=cwd, check=True)
        cmd = ["blood", "build", "--release", "-o", dest]
    return cwd, [str(arg) for arg in cmd], child, settings


def build(out, name, args, tokens, libs, go):
    sources, deps = inputs(name)
    files = fingerprints(sources + deps)
    cwd, cmd, child, settings = prepare(out, name, args.qq, args.cpus, args.c_prefix, libs, go=go)
    cpu_list = ",".join(map(str, args.cpus))
    print(f"Building {LABEL[name]}", flush=True)
    start = time.monotonic_ns()
    sp.run(["taskset", "-c", cpu_list] + cmd, cwd=cwd, env=child, check=True)
    elapsed = (time.monotonic_ns() - start) / 1e6
    exe = out / name
    if name == "qq":
        receipt = parse_build_json(exe.with_suffix(".json").read_bytes())
        host = build_host()
        check_release_receipt(receipt, exe, host=(host["os"], host["machine"]))
        settings["build_host"] = host
        shutil.copyfile(exe, out / (name + ".unstripped"))
    if name == "hyper":
        shutil.copyfile(out / "cargo/release/usage-hyper", exe)
        exe.chmod(0o755)
    if name == "blood":
        for filename, expected in files.items():
            require(digest(cwd / Path(filename).relative_to("blood")) == expected, filename)
    require(files == fingerprints(sources + deps), f"{name} source changed during build")
    sp.run(["strip", "--strip-all", exe], check=True)
    forbidden = [str(ROOT).encode(), str(out).encode(), *[s.encode() for s in ("/home/", "/Users/", "/tmp/")]]
    data = exe.read_bytes()
    require(not any(p in data for p in forbidden), f"{name} contains a local build path")
    if args.c_prefix:
        cmd = [item.replace(str(args.c_prefix), "PREFIX") for item in cmd]
    return dict(label=LABEL[name], files=files, binary_sha256=digest(exe), stripped_bytes=exe.stat().st_size,
                compile_ms=elapsed, build=[Path(cmd[0]).name,
                                           *[display_arg(s, out, args.qq, args.c_prefix) for s in cmd[1:]]],
                prod_o200k=sum(tokens[p] for p in sources), test_o200k=tokens["check.py"],
                qq_pretty_prod_o200k=tokens["pretty"] if name == "qq" else None, **settings)


def reference_build(manifest, name, manifest_hash):
    row = manifest["arms"][name]
    if "reference_build" in row:
        origin = row["reference_build"]
        require(isinstance(origin, dict), (name, "invalid reference build record"))
    else:
        archived = manifest.get("cohort_builds", {}).get(name, {})
        tools = {key: manifest["tools"][key] for key in (*REFERENCE_TOOLS[name], "strip")}
        origin = dict(origin_manifest_sha256=archived.get("sha256", manifest_hash),
                      base_commit=archived.get("base_commit", manifest["base_commit"]),
                      build_cpus=archived.get("build_cpus", manifest["build_cpus"]), tools=tools)
    return dict(origin, manifest_sha256=manifest_hash)


def verify_server_binaries(arms):
    seen = {}
    for name, row in arms.items():
        binary = row.get("binary_sha256")
        require(is_sha256(binary), (name, "invalid server digest"))
        size = row.get("stripped_bytes")
        require(type(size) is int and size > 0, (name, "invalid server size"))
        first = seen.setdefault(binary, name)
        require(first == name, (first, name, "duplicate server executable"))


def verify_reference_receipts(directory, manifest):
    verify_server_binaries(manifest["arms"])
    reused = {name: row for name, row in manifest["arms"].items() if "reference_build" in row}
    path = directory / REFERENCE_MANIFEST
    require(not path.is_symlink(), "reference build manifest must be a regular file")
    if not reused:
        require(not path.exists(), "unexpected reference build manifest")
        return
    require(path.is_file(), "reference build manifest is missing")
    raw = path.read_bytes()
    manifest_hash = sha256(raw).hexdigest()
    donor = parse_build_json(raw)
    verify_server_binaries(donor["arms"])
    recounted = {"prod_o200k", "test_o200k", "reference_build"}
    for name, row in reused.items():
        origin = row["reference_build"]
        require(name in REFERENCE_TOOLS and isinstance(origin, dict), (name, "invalid reference build record"))
        require(origin.get("manifest_sha256") == manifest_hash, (name, "reference build manifest changed"))
        require(name in donor["arms"], f"Reference build is missing {name}")
        require(identity_json(origin) == identity_json(reference_build(donor, name, manifest_hash)),
                (name, "reference build origin changed"))
        expected = {key: value for key, value in donor["arms"][name].items() if key not in recounted}
        actual = {key: value for key, value in row.items() if key not in recounted}
        require(identity_json(actual) == identity_json(expected), (name, "reference executable metadata changed"))


def read_references(directory, names):
    raw = (directory / "build.json").read_bytes()
    manifest = parse_build_json(raw)
    verify_reference_receipts(directory, manifest)
    manifest_hash = sha256(raw).hexdigest()
    rows = {}
    for name in names:
        require(name in manifest["arms"], f"Reference build is missing {name}")
        row = manifest["arms"][name]
        sources, deps = inputs(name)
        require(row["label"] == LABEL[name] and row["files"] == fingerprints(sources + deps),
                f"{name} reference sources do not match this checkout")
        binary = directory / name
        require(binary.is_file() and binary.stat().st_size == row["stripped_bytes"]
                and digest(binary) == row["binary_sha256"], f"{name} reference executable changed")
        rows[name] = dict(row, reference_build=reference_build(manifest, name, manifest_hash))
    return rows, raw


def copy_reference(directory, out, name, row, tokens):
    source, dest = directory / name, out / name
    shutil.copyfile(source, dest)
    require(digest(dest) == row["binary_sha256"], f"{name} reference executable changed during copy")
    dest.chmod(0o755)
    sources, deps = inputs(name)
    require(row["files"] == fingerprints(sources + deps), f"{name} source changed during preparation")
    return dict(row, prod_o200k=sum(tokens[path] for path in sources), test_o200k=tokens["check.py"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--seed", type=Path)
    parser.add_argument("--compiler-revision", help="git commit used to build the selected qq compiler")
    parser.add_argument("--arms", nargs="+", choices=LABEL, default=list(LABEL))
    parser.add_argument("--cpus", nargs="+", type=int, required=True)
    parser.add_argument("--c-prefix", type=Path, help="Debian-style local include and library prefix")
    parser.add_argument("--reuse-references", type=Path, metavar="BUILD",
                        help="reuse selected reference executables from an earlier build directory")
    args = parser.parse_args()
    out = args.out.resolve()
    args.qq = args.qq.resolve()
    if args.c_prefix:
        args.c_prefix = args.c_prefix.resolve()
    require(len(args.arms) == len(set(args.arms)), "duplicate arm")
    require(len(set(args.cpus)) == len(args.cpus) and set(args.cpus) <= os.sched_getaffinity(0), args.cpus)
    references, reference_manifest, reference_dir = {}, None, args.reuse_references
    if reference_dir is not None:
        reference_dir = reference_dir.resolve()
        require(out != reference_dir, "Use a separate output directory for reused references")
        references, reference_manifest = read_references(reference_dir, (name for name in args.arms if name != "qq"))
    fresh = set(args.arms) - references.keys()
    out.mkdir(parents=True)
    os.environ["QQ_STD"] = str(ROOT / "std")
    tools = {"clang": tool("clang"), "strip": tool("strip")}
    libs = archives(args.c_prefix) if "c" in fresh else {}
    if libs:
        tools["archives"] = {k: dict(version=v["version"], sha256=v["sha256"]) for k, v in libs.items()}
    if "qq" in args.arms:
        tools["qq"] = tool(args.qq)
        tools["qq"]["revision"] = args.compiler_revision
        tools["qq"]["safety"] = check_qq(args.qq, args.seed)
        tools["qq"]["std"] = fingerprints(sorted(p.name for p in (ROOT / "std").glob("*.qq")), ROOT / "std")
    go = None
    if fresh.intersection(GO):
        go, tools["go"] = go_toolchain(HERE / "go")
    if "hyper" in fresh:
        tools.update(rustc=tool(rust_tool("rustc"), "-V"), cargo=tool(rust_tool("cargo"), "-V"))
        tools["rustc"]["remap_path_prefix"] = ["ROOT=.", "OUT=./out", "CARGO_HOME=./cargo"]
    if "blood" in fresh:
        tools["blood"] = tool("blood", "-V")
    tokens = token_counts(args.qq, args.arms)
    launcher = out / "measure"
    sp.run(["clang", "-O2", "-std=c11", "-static", "-Wall", "-Wextra", "-Werror",
            HERE / "measure.c", "-o", launcher], check=True)
    rows = {}
    for name in args.arms:
        if name in references:
            rows[name] = copy_reference(reference_dir, out, name, references[name], tokens)
        else:
            rows[name] = build(out, name, args, tokens, libs, go)
            if name in GO:
                require(digest(go) == tools["go"]["sha256"], "Go toolchain changed during build")
    if libs:
        require(libs == archives(args.c_prefix), "C archives changed during build")
    if "qq" in tools:
        receipt_bytes = (out / "qq.json").read_bytes()
        rows["qq"]["receipt_sha256"] = sha256(receipt_bytes).hexdigest()
        receipt = parse_build_json(receipt_bytes)
        require(receipt["schema"] == 1 and "qq " + receipt["compiler"] == tools["qq"]["version"], "qq version")
        tools["qq"]["source_sha256"] = receipt["source_sha256"]
        require(tools["qq"]["sha256"] == digest(args.qq), "qq compiler changed during build")
        require(tools["qq"]["std"] == fingerprints(tools["qq"]["std"], ROOT / "std"), "SDK source changed")
    commit = source_revision()
    files = fingerprints(["../flagship.py", "../release.py", "../runtime.py", "../../direct_host.py",
                          "../../verify_receipts.py", "check.py", "build.py", "measure.c", "load.py",
                          "../rg/isolation.py", "../sibling_snapshot.py", "qq_release.py", "run.py",
                          "sibling_activity.py"])
    manifest = dict(base_commit=commit, tools=tools, arms=rows, build_cpus=args.cpus, harness=files,
                    launcher_sha256=digest(launcher))
    if references:
        (out / REFERENCE_MANIFEST).write_bytes(reference_manifest)
    verify_reference_receipts(out, manifest)
    (out / "build.json").write_text(json.dumps(manifest, indent=2) + "\n")


if __name__ == "__main__":
    main()
