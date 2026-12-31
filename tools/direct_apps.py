"""Run the flagship programs against their local reference results."""
from __future__ import annotations

from functools import partial
import gzip
import os
import subprocess
from threading import Timer

from apps.gzip.test_cli import check_stdout_aliases, decode_single_member
from apps.hash import fixtures as hashes
from apps.http.check import contract
from apps.rg import checks as search_checks
from apps.rg import fixtures as search
from direct_host import MissingDependency, OutputMismatch, early_status


def _run(command, folder, *args, stdin=None, status=0, stderr=b"", quiet=False):
    p = subprocess.run([*command, *args], cwd=folder, input=stdin, capture_output=True, timeout=30)
    if (p.returncode, p.stderr) != (status, stderr):
        message = f"{args!r} expected exit {status} and stderr {stderr!r}"
        raise OutputMismatch(message, p.returncode, p.stdout, p.stderr)
    if (quiet or status) and p.stdout:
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
    destination = folder / "manifest"

    def unchanged(path, previous):
        current = path.lstat()
        return (os.path.samestat(previous, current) and current.st_mode == previous.st_mode
                and current.st_nlink == 1 and path.read_bytes() == b"original")

    def publish(root, workers, mode, expected=None, *, status=0, stderr=b""):
        before = set(folder.iterdir())
        previous = hashes.seed_manifest(destination, b"original") if destination in before else None
        _run(command, folder, root, destination.name, workers, mode, quiet=True, status=status, stderr=stderr)
        if status:
            valid = unchanged(destination, previous)
        else:
            valid = hashes.manifest_matches(destination, expected, previous, check_mode=not windows)
        if not valid or set(folder.iterdir()) != before | {destination}:
            raise ValueError(f"wrong manifest or leftover file for {root} {workers} {mode}")

    expected = hashes.reference(tree)[0]
    modes = ("--no-fsync",) if windows else ("--no-fsync", "--durable")
    for mode in modes:
        for workers in ("1", "4"):
            publish("tree", workers, mode, expected)
    for sparse in ("empty-dir", "a"):
        if not windows:
            # Replace each link without writing through it to the previous manifest.
            alias = destination.rename(folder / "previous")
            original = alias.lstat()
            if sparse == "empty-dir":
                destination.symlink_to(alias.name)
            else:
                os.link(alias, destination)
        publish("tree/" + sparse, "4", "--no-fsync", hashes.reference(tree / sparse)[0])
        if not windows:
            if not unchanged(alias, original):
                raise ValueError(f"hash overwrote the linked manifest for {sparse}")
            alias.unlink()
    publish("tree", "1", "--sync", status=2)
    if windows:
        # Without a pinned directory sync handle, durable publication must fail before staging.
        publish("tree", "4", "--durable", status=1, stderr=hashes.PUBLISH_ERROR)
    else:
        (folder / "root-link").symlink_to("tree", target_is_directory=True)
        publish("root-link///", "1", "--no-fsync", status=1, stderr=hashes.PUBLISH_ERROR)
        hashes.check_batch_publication(folder, command, modes, mismatch=OutputMismatch)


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
    # A match in the first chunk must be withheld if a later chunk contains a NUL.
    (folder / "wide/late").write_bytes(b"spin_lock\n" + b"z" * 65536 + b"\0")
    _run(command, folder, "0", "fixed", "spin_lock", status=2)
    for args, diagnostic in search.regex_rejections("qq"):
        _run(command, folder, *args, status=2, stderr=diagnostic)

    def check(root, files, queries, mode="byte"):
        flags = ["repo"] if mode == "repo" else []
        for name, args in queries.items():
            expected = search.canonical({
                p.encode(): search.line_count(blob, *args)
                for p, blob in files.items() if mode == "byte" or search.included(p)
            })
            for workers in ("1", "4"):
                actual = _run(command, root, workers, *args, *flags)
                search_checks.compare(actual, expected, f"{mode}/{name} workers={workers}")

    queries = dict(search.QUERIES, coverage=search.COVERAGE_QUERY)
    for mode in ("byte", "repo"):
        check(folder, sample, queries, mode)

    # With one worker, 512 records of 128 bytes fill one batch. The extra match tests the final flush.
    batches = folder / "batches"
    files = {f"{i // 128}/{i:0121d}": b"edge\nplus\n" if i < 512 else b"plus\n" for i in range(513)}
    _write_files(batches, files)
    check(batches, files, {word: ("fixed", word) for word in ("edge", "plus", "absent")})


def _http(command, folder):
    # One worker must serve a peer while another request is waiting for its body.
    for workers in ("1", "2"):
        _http_server([*command, workers], folder)


def _http_server(command, folder):
    with subprocess.Popen(command, cwd=folder, bufsize=0,
                          stdout=subprocess.PIPE, stderr=subprocess.PIPE) as proc:
        expired = False

        def stop():
            nonlocal expired
            expired = True
            proc.kill()

        timer = Timer(30, stop)
        timer.start()
        checked = False
        line = b""
        try:
            line = proc.stdout.readline(80)
            if not line.startswith(b"PORT ") or not line[5:].strip().isdigit():
                raise ValueError(f"HTTP startup failed, received {line!r}")
            port = int(line[5:])
            if not 0 < port < 65536:
                raise ValueError(f"invalid HTTP port {port}")
            contract(port, qq_checks=True)
            checked = True
        finally:
            timer.cancel()
            timer.join()
            status = proc.poll() if checked else early_status(proc)
            if status is None:
                proc.kill()
            out, err = proc.communicate(timeout=5)
            if expired:
                raise TimeoutError("HTTP server timed out")
            if status is not None:
                raise OutputMismatch("HTTP server exited", status, line + out, err)
        if out or err:
            raise ValueError(f"unexpected HTTP stdout {out[:160]!r}, stderr {err[:160]!r}")


def _gzip(command, folder, *, windows=False):
    initial = set(folder.iterdir())

    def mode(path):
        return None if windows else path.stat().st_mode

    def run(*args, output=None, stdout=b"", **checks):
        files = set(folder.iterdir())
        keep = {p: (mode(p), p.read_bytes()) for p in files - initial if p != output}
        # A replacement must keep mode zero even though the staging file starts writable.
        check_mode = not windows and output is not None and output in files
        if check_mode:
            output.chmod(0)
        if _run(command, folder, *args, **checks) != stdout:
            raise ValueError(f"gzip {args!r} produced unexpected stdout")
        if output is not None:
            files.add(output)
        if check_mode:
            if output.stat().st_mode & 0o777:
                raise ValueError(f"gzip {args!r} changed output permissions")
            output.chmod(0o600)
        if set(folder.iterdir()) != files:
            raise ValueError(f"gzip {args!r} changed the wrong files")
        for path, (before, data) in keep.items():
            if mode(path) != before:
                raise ValueError(f"gzip {args!r} changed permissions on {path.name}")
            if path.read_bytes() != data:
                raise ValueError(f"gzip {args!r} changed {path.name}")

    # Number the chunks so that repeating a block changes the decoded bytes.
    chunk = bytes(range(254))
    content = b"".join(i.to_bytes(2, "little") + chunk for i in range(513)) + b"last"
    (folder / "input").write_bytes(content)
    limit = b"qq-gzip: decoded byte limit exceeded\n"
    if not windows:
        (folder / "level-6.gz").write_bytes(b"original")
    for level in ("1", "6", "9"):
        archive = folder / f"level-{level}.gz"
        run("input", archive.name, level, output=archive)
        if decode_single_member(archive.read_bytes()) != content:
            raise ValueError(f"gzip level {level} did not round-trip")
        run("-t", archive.name, str(len(content)))
        run("-t", archive.name, str(len(content) - 1), status=1, stderr=limit)

    run("-", "-", "6", stdin=content, stdout=(folder / "level-6.gz").read_bytes())
    output = folder / "plain"
    run("-d", "level-6.gz", output.name, str(len(content)), output=output)
    if output.read_bytes() != content:
        raise ValueError("wrong single-member gzip extraction")

    # A stored member spans a read. Both members share the same decoded byte limit.
    joined = gzip.compress(content[:65536], compresslevel=0, mtime=0) + gzip.compress(content[65536:], mtime=0)
    run("-d", "-", "-", str(len(content)), stdin=joined, stdout=content)
    run("-t", "-", str(len(content)), stdin=joined)
    run("-t", "-", str(len(content) - 1), stdin=joined, status=1, stderr=limit)
    source = folder / "joined.gz"
    output.write_bytes(b"original")
    args = ("-d", source.name, output.name)

    # A bad second checksum must discard the first member already written to the staging file.
    damaged = bytearray(joined)
    damaged[-8] ^= 1
    source.write_bytes(damaged)
    invalid = b"qq-gzip: invalid gzip stream or checksum\n"
    run(*args, str(len(content)), status=1, stderr=invalid)
    run("-t", source.name, str(len(content)), status=1, stderr=invalid)

    source.write_bytes(joined)
    alias = b"qq-gzip: output aliases input\n"
    run("input", "input", status=1, stderr=alias)
    run("-d", source.name, source.name, status=1, stderr=alias)
    run("-t", source.name, str(len(content)))
    run(*args, str(len(content) - 1), status=1, stderr=limit)
    run(*args, str(len(content)), output=output)
    if output.read_bytes() != content:
        raise ValueError("wrong concatenated gzip extraction")
    if not windows:
        check_stdout_aliases(command, folder)


def _data(command, folder):
    try:
        from apps.data import fixtures as data
    except ModuleNotFoundError as e:
        if e.name != "tomllib":
            raise
        raise MissingDependency("data controls require tomllib (Python 3.11 or later)", name=e.name) from e

    root = folder / "controls"
    for fixture, expected in data.controls(root):
        actual = _run(command, fixture, "keyed", *data.INPUTS, status=int(expected is None))
        if expected is not None and actual != expected:
            raise ValueError(f"wrong report for {fixture.name}")
    smoke, invalid = data.cli_controls(root)
    for _, status, args in invalid:
        _run(command, smoke, *args, status=status)


APPS = {
    "hash": ("hash.qq", _hash),
    "rg": ("search.qq", _rg),
    "http": ("http.qq", _http),
    "gzip": ("main.qq", _gzip),
    "data": ("data.qq", _data),
}


def for_target(name, target):
    file, oracle = APPS[name]
    if target == "x86_64-windows" and name in ("hash", "rg", "gzip"):
        oracle = partial(oracle, windows=True)
    return file, oracle
