"""Run the flagship programs against their local reference results."""
from __future__ import annotations

from functools import partial
import subprocess
from threading import Timer

from apps.gzip.test_cli import decode_single_member
from apps.hash import fixtures as hashes
from apps.http.check import contract
from apps.rg import fixtures as search


def _run(command, folder, *args, error=None, quiet=False):
    p = subprocess.run([*command, *args], cwd=folder, capture_output=True, timeout=30)
    if error is not None:
        if (p.returncode, p.stdout, p.stderr) != (1, b"", error):
            raise ValueError(f"{args!r} expected {error!r}, exit {p.returncode}, stderr {p.stderr[:160]!r}")
    elif p.returncode or p.stderr:
        raise ValueError(f"{args!r} exit {p.returncode}, stdout {len(p.stdout)} bytes, stderr {p.stderr[:240]!r}")
    if quiet and p.stdout:
        raise ValueError(f"{args!r} unexpected stdout {p.stdout[:160]!r}")
    return p.stdout


def _write_files(root, sample):
    for name, content in sample.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)


def _hash(command, folder, *, windows=False):
    tree = folder / "tree"
    if windows:
        # The POSIX tree includes links, a FIFO and names outside the active ANSI code page.
        sizes = (0, 55, 56, 64, hashes.BLOCK, hashes.BLOCK + 1)
        sample = {f"chunks/size-{n}": b"x" * n for n in sizes}
        sample.update({"a/x": b"x", "a-b": b"-", "a.y": b".", "with space": b"space"})
        _write_files(tree, sample)
        (tree / "empty-dir").mkdir()
    else:
        hashes.create_edge(tree)
    expected, _, _ = hashes.reference(tree)
    for workers in ("1", "4"):
        mode = "--no-fsync" if windows or workers == "1" else "--durable"
        manifest = "manifest-" + workers
        _run(command, folder, "tree", manifest, workers, mode, quiet=True)
        if (folder / manifest).read_bytes() != expected:
            raise ValueError(f"wrong manifest with {workers} workers")
    if windows:
        # Without a pinned directory sync handle, durable publication must fail before staging.
        destination = folder / "durable"
        destination.write_bytes(b"original")
        before = set(folder.iterdir())
        _run(command, folder, "tree", destination.name, "4", "--durable", error=b"could not publish manifest\n")
        if set(folder.iterdir()) != before or destination.read_bytes() != b"original":
            raise ValueError("rejected durable write changed the output directory")


def _windows_search(folder):
    # Keep the wide directory and crossing read boundaries, using Win32 path components.
    sample = {
        "main.c": b"spin_lock spin_lock\r\nEXPORT_SYMBOL_GPL(fun)\nstart_kernel(void)",
        "deep/name with spaces": "café spin_lock\n".encode(),
        "deep/words": b"x" * 65532 + b"spin_lock\n",
        "deep/regex": b"!" * 65529 + b"EXPORT_SYMBOL(_a1)\n",
        "declarations.h": b"\tstruct item {\nunion 9invalid {\n",
        "empty": b"",
        "binary": b"spin_lock\n\0start_kernel(void)",
        "tools/drop": b"spin_lock\nstruct ignored {\n",
        "drivers/net/wireless/drop": b"spin_lock\n",
        "drivers/net/deeper/wireless/keep": b"spin_lock\n",
        "arch/arm64/deep/keep.dts": b"spin_lock\n",
        "arch/arm/drop.dts": b"spin_lock\n",
    }
    for i in range(141):
        sample[f"wide/test-{i}.c"] = b"spin_lock\n" if i % 3 else b"no match"
    _write_files(folder, sample)
    search.add_rules(folder)
    (folder / ".git" / "skip").write_bytes(b"spin_lock")
    return sample


def _rg(command, folder, *, windows=False):
    sample = _windows_search(folder) if windows else search.controls(folder)
    queries = dict(search.QUERIES, coverage=search.COVERAGE_QUERY)
    for mode in ([], ["repo"]):
        for name, args in queries.items():
            expected = search.canonical({
                p.encode(): search.line_count(blob, *args)
                for p, blob in sample.items() if not mode or search.included(p)
            })
            actual = _run(command, folder, "4", *args, *mode)
            if search.normalize(actual) != expected:
                raise ValueError(f"wrong {name} matches in {mode or 'byte'} mode")


def _http(command, folder):
    with subprocess.Popen([*command, "2"], cwd=folder, bufsize=0,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        timer = Timer(30, proc.kill)
        timer.start()
        try:
            line = proc.stdout.readline(80)
            if not line.startswith(b"PORT ") or not line[5:].strip().isdigit():
                raise ValueError(f"HTTP startup failed, received {line!r}")
            port = int(line[5:])
            if not 0 < port < 65536:
                raise ValueError(f"invalid HTTP port {port}")
            contract(port)
            if proc.poll() is not None:
                raise ValueError(f"HTTP server exited with {proc.returncode}")
        finally:
            timer.cancel()
            proc.kill()
            out, err = proc.communicate(timeout=5)
        if out or err:
            raise ValueError(f"unexpected HTTP stdout {out[:160]!r}, stderr {err[:160]!r}")


def _gzip(command, folder):
    # Cross two input blocks and include a tail that does not fill a word.
    content = bytes(range(256)) * 513 + b"last"
    (folder / "input").write_bytes(content)
    for level in ("1", "6", "9"):
        output = f"level-{level}.gz"
        _run(command, folder, "input", output, level, quiet=True)
        if decode_single_member((folder / output).read_bytes()) != content:
            raise ValueError(f"gzip level {level} did not round-trip")
        _run(command, folder, "-t", output, str(len(content)), quiet=True)
        _run(command, folder, "-t", output, str(len(content) - 1), error=b"qq-gzip: decoded byte limit exceeded\n")
        if (folder / "input").read_bytes() != content:
            raise ValueError(f"gzip level {level} altered the input")


def _data(command, folder):
    try:
        from apps.data import fixtures as data
    except ModuleNotFoundError as e:
        if e.name != "tomllib":
            raise
        raise RuntimeError("data controls require tomllib (Python 3.11 or later)") from e

    for fixture, expected in data.controls(folder / "controls"):
        actual = _run(command, fixture, "keyed", *data.INPUTS, error=b"" if expected is None else None)
        if expected is not None and actual != expected:
            raise ValueError(f"wrong report for {fixture.name}")


APPS = {
    "hash": ("hash.qq", _hash),
    "rg": ("search.qq", _rg),
    "http": ("http.qq", _http),
    "gzip": ("main.qq", _gzip),
    "data": ("data.qq", _data),
}


def for_target(name, target):
    file, oracle = APPS[name]
    if target == "x86_64-windows" and name in ("hash", "rg"):
        oracle = partial(oracle, windows=True)
    return file, oracle
