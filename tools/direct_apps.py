"""Run the flagship programs against their local reference results."""
from __future__ import annotations

import subprocess
from threading import Timer

from apps.data import fixtures as data
from apps.gzip.test_cli import decode_single_member
from apps.hash import fixtures as hashes
from apps.http.check import contract
from apps.rg import fixtures as search


def _run(command, folder, *args, reject=False):
    p = subprocess.run([*command, *args], cwd=folder, capture_output=True, timeout=30)
    if reject:
        if p.returncode != 1 or p.stdout or b"qq trap" in p.stderr:
            raise ValueError(f"{args!r} expected rejection, exit {p.returncode}, stderr {p.stderr[:160]!r}")
    elif p.returncode or p.stderr:
        raise ValueError(f"{args!r} exit {p.returncode}, stderr {p.stderr[:240]!r}")
    return p.stdout


def _hash(command, folder):
    tree = folder / "tree"
    hashes.create_edge(tree)
    expected, _, _ = hashes.reference(tree)
    for workers, mode in (("1", "--no-fsync"), ("4", "--durable")):
        manifest = "manifest-" + workers
        _run(command, folder, "tree", manifest, workers, mode)
        if (folder / manifest).read_bytes() != expected:
            raise ValueError(f"wrong manifest with {workers} workers")


def _rg(command, folder):
    sample = search.controls(folder)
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
    with subprocess.Popen([*command, "2"], cwd=folder, stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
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
            proc.wait()


def _gzip(command, folder):
    # Cross two input blocks and include a tail that does not fill a word.
    content = bytes(range(256)) * 513 + b"last"
    (folder / "input").write_bytes(content)
    for level in ("1", "6", "9"):
        output = f"level-{level}.gz"
        _run(command, folder, "input", output, level)
        if decode_single_member((folder / output).read_bytes()) != content:
            raise ValueError(f"gzip level {level} did not round-trip")
        _run(command, folder, "-t", output, str(len(content)))
        _run(command, folder, "-t", output, str(len(content) - 1), reject=True)
        if (folder / "input").read_bytes() != content:
            raise ValueError(f"gzip level {level} altered the input")


def _data(command, folder):
    for fixture, expected in data.controls(folder / "controls"):
        actual = _run(command, fixture, "keyed", *data.INPUTS, reject=expected is None)
        if expected is not None and actual != expected:
            raise ValueError(f"wrong report for {fixture.name}")


APPS = {
    "hash": ("hash.qq", _hash),
    "rg": ("search.qq", _rg),
    "http": ("http.qq", _http),
    "gzip": ("main.qq", _gzip),
    "data": ("data.qq", _data),
}
