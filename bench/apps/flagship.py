"""Shared build, source accounting and executable checks for the flagship apps."""
import argparse
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import tomllib
from concurrent.futures import ThreadPoolExecutor
from contextlib import nullcontext
from decimal import Decimal
from fnmatch import fnmatchcase
from pathlib import Path
from statistics import quantiles

HERE = Path(__file__).resolve().parent
if __name__ == "__main__":
    sys.path.insert(0, str(HERE.parent))

from agent_cost.compare_langs import qq_sources, tokenize_batch
from direct_host import unique_fields
from measure import run
from apps.release import (GO_BUILD_OVERRIDES, MAX_SOURCE_LINES, check_release_modules, check_release_receipt,
                          check_source_limits)

ROOT = HERE.parents[1]
APPS = {
    "gzip": ("main.qq", "cli.qq", "stream.qq"),
    "rg": ("search.qq", "ignore.qq", "ignore_class.qq"), "http": ("http.qq",),
    "hash": ("hash.qq",), "data": ("data.qq",),
}
QQ_PROGRAMS = ("qq",)
SAFETY_CHECKS = ("root_unsafe_blocks", "root_uses_mem", "root_extern",
                 "ownership_errors", "possible_leaks", "disproved")
_CARGO_ENV_UNSET = ("RUSTFLAGS", "CARGO_ENCODED_RUSTFLAGS", "CARGO_BUILD_RUSTFLAGS",
                    "CARGO_TARGET_*_RUSTFLAGS", "CARGO_PROFILE_RELEASE_*")


def digest(path):
    with path.open("rb") as f:
        return hashlib.file_digest(f, "sha256").hexdigest()


def linked_libraries(binary, *, cwd=None, env=None):
    """Record the library identities resolved by ldd outside timed execution."""
    directory = Path(cwd) if cwd is not None else Path.cwd()
    child = dict(os.environ if env is None else env, LC_ALL="C")
    result = subprocess.run(["ldd", binary], cwd=directory, text=True, capture_output=True, timeout=20, env=child)
    output = result.stdout + result.stderr
    if result.returncode:
        if "not a dynamic executable" in output:
            return []
        raise RuntimeError(f"Could not inspect linked libraries for {binary}\n{output[-2000:]}")
    libraries = []
    for line in result.stdout.splitlines():
        name, arrow, target = line.strip().partition(" => ")
        location, address, _ = (target if arrow else name).rpartition(" (0x")
        if not address:
            if arrow:
                raise ValueError(f"Could not resolve {name} for {binary}")
            continue
        if not arrow and location in ("linux-vdso.so.1", "linux-gate.so.1"):
            continue
        path = (directory / location).resolve(strict=True)
        libraries.append(dict(name=name if arrow else Path(location).name, path=str(path),
                              sha256=digest(path), bytes=path.stat().st_size))
    return libraries


def source_revision():
    # A source archive can be unpacked inside someone else's Git checkout.
    git_dir = ROOT / ".git"
    if not git_dir.exists():
        return None
    git_env = {key: value for key, value in os.environ.items() if key != "GIT_COMMON_DIR"}
    git = run(["git", "--git-dir", git_dir, "--work-tree", ROOT, "rev-parse", "--verify", "HEAD"],
              cwd=ROOT, env=git_env, ok_codes=(0, 128))
    return git.stdout.strip() if git.returncode == 0 else None


def std_snapshot():
    # Unlike glob, iterdir propagates errors when the directory cannot be listed.
    paths = sorted(p for p in (ROOT / "std").iterdir() if p.name.endswith(".qq"))
    if not paths:
        raise ValueError("No standard library sources found")
    return {p.name: digest(p) for p in paths}


def source_snapshot(here, driver, manifests, sources):
    validators = ["../release.py", "../../direct_host.py", "../../verify_receipts.py"]
    files = driver + validators + manifests + [f for paths in sources.values() for f in paths]
    hashes = {f: digest(here / f) for f in files}
    std = hashlib.sha256()
    for name, checksum in std_snapshot().items():
        std.update(name.encode() + b"\0" + bytes.fromhex(checksum))
    hashes["std/*.qq"] = std.hexdigest()
    return hashes


def pause_reason(marker):
    """Only an absent directory entry permits the next sample."""
    if marker is None:
        return None
    try:
        marker.lstat()
    except FileNotFoundError:
        return None
    except OSError as error:
        return f"could not check pause marker {marker}: {error}"
    return f"paused by {marker}"


def checkpoint(marker):
    if reason := pause_reason(marker):
        print(f"Measurement {reason}", file=sys.stderr)
        raise SystemExit(75)


def order(programs, index):
    # A Williams square balances positions and immediate predecessors. For
    # odd sizes, append the reversed square.
    n = len(programs)
    offsets = [j // 2 if j % 2 == 0 else n - 1 - j // 2 for j in range(n)]
    row = [programs[(index + offset) % n] for offset in offsets]
    return row[::-1] if n % 2 and index // n % 2 else row


def median_iqr_ms(samples):
    # Keep quarter-nanosecond interpolation exact until the final display conversion.
    q1, median, q3 = quantiles((Decimal(s["ns"]) for s in samples), method="inclusive")
    return median / 1_000_000, (q3 - q1) / 1_000_000


def token_inputs(qq, here, files):
    """Count lines before separating top-level qq tests from each registered module."""
    sources = {p: (here / p).read_text(encoding="utf8") for names in files.values() for p in names}
    lines = {p: len(text.splitlines()) for p, text in sources.items()}
    if any(count > MAX_SOURCE_LINES for count in lines.values()):
        raise ValueError("An application source exceeds 500 lines")
    for p in files["qq"]:
        parts = qq_sources(qq, here / p, sources[p], None)
        sources[p] = parts["qq_code"]
        sources[f"tests/{p}"] = parts["qq_tests"]
        sources[f"pretty/{p}"] = parts["qq_pretty"]
    return sources, lines


def source_sizes(qq, here, files, shared_tests):
    sources, lines = token_inputs(qq, here, files)
    for p in shared_tests:
        sources[p] = (here / p).read_text(encoding="utf8")
    tokens = tokenize_batch(sources)
    if not tokens:
        raise RuntimeError("Install js-tiktoken and set QQ_TIKTOKEN_PATH to its directory")
    result = {}
    for lang, names in files.items():
        result[lang] = dict(loc=sum(lines[p] for p in names), prod_o200k=sum(tokens[p]["o200k"] for p in names),
                            test_o200k=0, files=names)
    result["qq"]["test_o200k"] = sum(tokens[f"tests/{p}"]["o200k"] for p in files["qq"])
    result["qq"]["qq_pretty_prod_o200k"] = sum(tokens[f"pretty/{p}"]["o200k"] for p in files["qq"])
    result["shared_fixture_o200k"] = sum(tokens[p]["o200k"] for p in shared_tests)
    return result


def cargo_release(manifest, target, *, cargo="cargo", jobs=2):
    """Pin the manifest's release settings over any machine-wide development profile."""
    with manifest.open("rb") as file:
        profile = tomllib.load(file).get("profile", {}).get("release", {})
    args = [cargo, "build", "--frozen", "--release", "--jobs", str(jobs),
            "--manifest-path", manifest, "--target-dir", target]
    # Keep Cargo's release defaults where the manifest does not specify a value.
    defaults = {"opt-level": 3, "lto": False, "codegen-units": 16}
    for key, value in defaults.items():
        args.extend(["--config", f"profile.release.{key}={json.dumps(profile.get(key, value))}"])
    return [*args, "--config", "profile.release.incremental=false"]


def cargo_release_env(base=None):
    """Keep Cargo configuration files and discard inherited release overrides."""
    base = os.environ if base is None else base
    child = {key: value for key, value in base.items()
             if not any(fnmatchcase(key, pattern) for pattern in _CARGO_ENV_UNSET)}
    child["CARGO_INCREMENTAL"] = "0"
    return child, {"cargo_environment": {"unset": list(_CARGO_ENV_UNSET)}, "cargo_incremental": "0"}


def go_release_env(base=None):
    """Ignore local build flags and workspace configuration for Go references."""
    settings = GO_BUILD_OVERRIDES.copy()
    return dict(os.environ if base is None else base, **settings), {"go_environment": settings}


def compile_one(work, name, args, cwd, artifact=None, *, env=None):
    exe = work / "bin" / name
    if artifact is None:
        args = [*args, "-o", exe]
    profile = {}
    if Path(args[0]).name == "cargo" and "--release" in args:
        env, profile = cargo_release_env(env)
    print(f"Building {name}", flush=True)
    start = time.monotonic_ns()
    run(args, cwd=cwd, env=env)
    elapsed = time.monotonic_ns() - start
    if artifact:
        shutil.copyfile(artifact, exe)
        exe.chmod(0o755)
    original = digest(exe)
    run(["strip", "--strip-all", exe])
    return dict(argv=list(map(str, args)), cwd=str(cwd), compile_ns=elapsed,
                built_sha256=original, sha256=digest(exe), bytes=exe.stat().st_size, source=name, **profile)


def parse_build_json(data):
    return json.loads(data, object_pairs_hook=unique_fields)


def identity_json(identity):
    # Python equality treats 1, 1.0 and True as equal even inside nested lists and objects.
    return json.dumps(identity, sort_keys=True, allow_nan=False)


def receipt(work, program, version):
    proof = parse_build_json((work / "receipt.json").read_bytes())
    exe, stripped = work / "release", work / "stripped"
    check_release_receipt(proof, exe)
    if ("qq " + proof["compiler"] != version or proof["reachable_extern_count"] != 0
            or program["built_sha256"] != proof["artifact_sha256"]
            or type(program["bytes"]) is not int or program["bytes"] != stripped.stat().st_size
            or program["sha256"] != digest(stripped)):
        raise ValueError("qq build did not match its receipt")
    return proof


def _qq_build_args(qq, source):
    return [qq, "build", "--release", source]


def verify_receipts(work, info, source):
    program = info["programs"]["qq"]
    argv, cwd = program.get("argv"), program.get("cwd")
    if (not isinstance(argv, list) or len(argv) != 6 or not all(isinstance(arg, str) for arg in argv)
            or not isinstance(cwd, str)):
        raise ValueError("Prepared command does not match qq build --release")
    compiler, output, checkout = Path(argv[0]), Path(argv[-1]), Path(cwd)
    # Prepared paths describe the original build. A copy still replays by digest.
    built_source = checkout / source.relative_to(ROOT)
    expected = [*_qq_build_args(compiler, built_source), "-o", output]
    if (any(not path.is_absolute() or ".." in path.parts for path in (compiler, output, checkout))
            or output.parts[-2:] != ("bin", "qq") or argv != list(map(str, expected))):
        raise ValueError("Prepared command does not match qq build --release")
    compiler_hash = info.get("qq_sha256")
    if compiler_hash is None:
        raise ValueError("Prepared build has no qq compiler digest. Run prepare again.")
    check_compiler(compiler_hash, recorded=compiler)
    proof = receipt(work, program, info["tools"]["qq"])
    saved = info.get("receipt")
    if identity_json(proof) != identity_json(saved):
        raise ValueError("Build receipt changed since prepare")
    return proof


def check_safety_counts(safety, source, proof=None):
    if not isinstance(safety, dict):
        raise ValueError(f"{source} is missing a valid qq safety record")
    expected = dict.fromkeys(SAFETY_CHECKS, 0)
    if proof is not None:
        expected["extern"] = 0
        expected.update({key: proof[key] for key in ("reachable_trust_count", "reachable_extern_count")})
    failed = [key for key, count in expected.items() if type(safety.get(key)) is not int or safety[key] != count]
    if safety.get("ok") is not True or failed:
        raise ValueError(f"{source} failed qq safety checks for {', '.join(failed) or 'ok'}")


def verify_prepared_qq(work, info, source):
    proof = verify_receipts(work, info, source)
    check_safety_counts(info.get("safety"), source, proof)


def _check_safety(qq, source, child):
    safety = parse_build_json(run([qq, "safety", "--json", source], cwd=ROOT, env=child).stdout)
    check_safety_counts(safety, source)
    return safety


def _checked_inputs(app, compiler_sha256):
    files = {name: digest(HERE / app / name) for name in APPS[app]}
    snapshot = identity_json([compiler_sha256, files, std_snapshot()])
    return app + ":" + hashlib.sha256(snapshot.encode()).hexdigest()


def check_qq(qq, source, *, cutover=False, env=None, compare_env=None):
    """Check the exact app and standard library used for the release build."""
    child = dict(os.environ if env is None else env, QQ_STD=str(ROOT / "std"))
    if compare_env is not None:
        compare_env["QQ_BENCH_CHECKED"] = _checked_inputs(source.parent.name, digest(qq))
    names = APPS.get(source.parent.name, ())
    sources = [source.with_name(name) for name in names] if names and names[0] == source.name else [source]
    for path in sources:
        check_source_limits(path)
    run([qq, "fmt", "--check", *sources], cwd=ROOT, env=child)
    graph = run([qq, "map", "--summary", "--no-std", "--json", *sources], cwd=ROOT, env=child)
    check_release_modules(sources, parse_build_json(graph.stdout))
    args = [qq, "check", "--dead", "--warn-leaks"]
    for path in sources:
        run([*args, path], cwd=ROOT, env=child)
        if cutover:
            run([*args, "--safety-cfg-cutover", path], cwd=ROOT, env=child)
    return [_check_safety(qq, path, child) for path in sources][0]


def check_compiler(prepared_sha256, *, selected=None, recorded=None):
    """Check the selected compiler or fall back to its recorded build path."""
    selected = selected or os.environ.get("QQ_BIN")
    compiler = Path(selected) if selected else recorded
    if compiler is None:
        return
    if not compiler.is_file():
        raise ValueError("Cannot find the prepared qq compiler. Set QQ_BIN to a byte-identical copy.")
    if digest(compiler) != prepared_sha256:
        raise ValueError("The selected qq compiler differs from the prepared build")
    # A rebuild or source save can fall between the launcher checks and the runner.
    expected = os.environ.get("QQ_BENCH_CHECKED")
    if expected is not None:
        app = expected.partition(":")[0]
        if app not in APPS or _checked_inputs(app, prepared_sha256) != expected:
            raise ValueError("The compiler or qq sources changed since the comparison checks started")


def mount_identity(path):
    # The descriptor identifies the active mount even for bind mounts and stacked mountpoints.
    fd = os.open(path, os.O_PATH | os.O_CLOEXEC)
    try:
        with open(f"/proc/self/fdinfo/{fd}", "rb") as info:
            mount_id = next((line.split()[1] for line in info if line.startswith(b"mnt_id:")), b"")
        with open("/proc/self/mountinfo", "rb") as mounts:
            for line in mounts:
                if line.startswith(mount_id + b" "):
                    mount, filesystem = line.split(b" - ", 1)
                    fs_type, _, super_options = filesystem.rstrip(b"\n").split(None, 2)
                    parts = mount.split(b" ", 6)
                    # Filesystem options can change while the mount ID and per-mount flags stay fixed.
                    return dict(mount_id=int(mount_id), device=parts[2].decode(), filesystem=fs_type.decode(),
                                vfs_options=parts[5].decode().split(","),
                                super_options_sha256=hashlib.sha256(super_options).hexdigest())
    finally:
        os.close(fd)
    raise ValueError(f"cannot identify measurement mount for {path}")


def valid_mount_record(mount):
    if not isinstance(mount, dict):
        return False
    mount_id, device, fs_type, options = (mount.get(key) for key in ("mount_id", "device", "filesystem", "vfs_options"))
    fingerprint = mount.get("super_options_sha256")
    return (type(mount_id) is int and mount_id > 0 and isinstance(device, str)
            and re.fullmatch(r"[0-9]+:[0-9]+", device) is not None
            and isinstance(fs_type, str) and bool(fs_type)
            and isinstance(options, list) and bool(options)
            and all(isinstance(option, str) and option for option in options)
            and ("super_options_sha256" not in mount or
                 isinstance(fingerprint, str) and re.fullmatch(r"[0-9a-f]{64}", fingerprint) is not None))


def valid_mount_records(records):
    # The same mount can serve several paths. Legacy reports may omit the options digest.
    seen = {}
    for mount in records:
        if not valid_mount_record(mount):
            return False
        known = seen.setdefault(mount["mount_id"], {})
        for field in ("device", "filesystem", "vfs_options", "super_options_sha256"):
            if field in mount and known.setdefault(field, mount[field]) != mount[field]:
                return False
    return True


def valid_rss(kib, page_size, *, limit=1 << 64):
    # Linux reports wait4 and VmHWM in whole pages, converted to KiB.
    return (type(page_size) is int and 4096 <= page_size <= 65536 and page_size & (page_size - 1) == 0
            and (kib is None or type(kib) is int and 0 < kib < limit and kib * 1024 % page_size == 0))


def rss_page_size(host):
    # Older gzip and hash reports can only establish the minimum alignment on supported Linux hosts.
    return host.get("pagesize", 4096) if isinstance(host, dict) else None


def _process_status(pid):
    # Open before communicate can reap the child and free its PID for reuse.
    try:
        return open(f"/proc/{pid}/status", "rb")
    except (FileNotFoundError, ProcessLookupError):
        return nullcontext()


def _observe(status, done):
    peak = 0
    try:
        while status is not None:
            match = re.search(rb"^VmHWM:\s+(\d+) kB$", status.read(), re.MULTILINE)
            if match:
                peak = max(peak, int(match[1]))
            if done.wait(0.001):
                break
            status.seek(0)
    except (FileNotFoundError, ProcessLookupError):
        pass
    return peak or None


def vmhwm(argv, *, cwd, env=None, stdout=subprocess.PIPE, timeout=240, umask=-1):
    """Sample a fresh Linux process outside timing. Return None if it exits before observation."""
    done = threading.Event()
    with subprocess.Popen(argv, cwd=cwd, env=env, stdout=stdout, stderr=subprocess.PIPE, umask=umask) as child:
        try:
            with _process_status(child.pid) as status, ThreadPoolExecutor(1) as pool:
                peak = pool.submit(_observe, status, done)
                try:
                    out, err = child.communicate(timeout=timeout)
                finally:
                    done.set()
        except BaseException:
            child.kill()
            child.communicate()
            raise
    return subprocess.CompletedProcess(argv, child.returncode, out, err), peak.result()


def build_qq(work, qq, source, *, cutover=False):
    work = work.resolve()
    os.environ["QQ_STD"] = str(ROOT / "std")
    os.environ["TMPDIR"] = str(work)
    (work / "bin").mkdir()
    args = _qq_build_args(qq, source)
    program = compile_one(work, "qq", args, ROOT)
    safety = check_qq(qq, source, cutover=cutover)
    # Rebuild with a receipt outside the timer and compare before and after stripping.
    run([*args, "--receipt", work / "receipt.json", "-o", work / "release"], cwd=ROOT)
    run(["strip", "--strip-all", "-o", work / "stripped", work / "release"])
    proof = receipt(work, program, run([qq, "--version"], cwd=ROOT).stdout.strip())
    check_safety_counts(safety, source, proof)
    return {"qq": program}, proof, {k: v for k, v in safety.items() if isinstance(v, int)}


def main():
    parser = argparse.ArgumentParser(description="Check the flagship app roots or compare one using its own runner.")
    parser.add_argument("--qq", type=Path, default=os.environ.get("QQ_BIN", ROOT / "bin/qq"))
    parser.add_argument("--safety-cfg-cutover", action="store_true", help="also check with the new safety analysis")
    parser.add_argument("app", choices=APPS, nargs="?")
    parser.add_argument("--compare", nargs=argparse.REMAINDER, metavar="ARGS",
                        help="pass remaining arguments to run.py (measure for data, hash and rg) "
                             "after checks. Linux data, hash, gzip and rg require isolation. Pin gzip to one CPU")
    args = parser.parse_args()
    if args.compare is not None and args.app is None:
        parser.error("choose an app before --compare")
    qq = args.qq.resolve()
    compare_env = None if args.compare is None else dict(os.environ, QQ_BIN=str(qq))
    failed = False
    for name in ([args.app] if args.app else APPS):
        try:
            safety = check_qq(qq, HERE / name / APPS[name][0], cutover=args.safety_cfg_cutover, compare_env=compare_env)
        except (OSError, RuntimeError, ValueError) as exc:
            print(f"{name} failed\n{exc}", file=sys.stderr)
            failed = True
            continue
        fields = ("root_unsafe_blocks", "root_uses_mem", "root_extern", "reachable_trust_count")
        print(name, *(f"{key}={safety[key]}" for key in fields), flush=True)
    if failed or args.compare is None:
        return int(failed)

    # Leave preparation, input checks, balancing and replay with the workload.
    runner = HERE / args.app / "run.py"
    options = args.compare
    if args.app in ("rg", "hash", "data"):
        options = ["measure", *options]
    elif args.app == "gzip":
        options = ["--comparison", *options, "--qq-bin", str(qq)]
    elif args.app == "http":
        options = ["--comparison", *options]
    if args.app in ("data", "hash", "gzip", "rg") and sys.platform == "linux" and "--require-isolation" not in options:
        options.append("--require-isolation")
    return subprocess.call([sys.executable, "-B", runner, *options], env=compare_env)


if __name__ == "__main__":
    raise SystemExit(main())
