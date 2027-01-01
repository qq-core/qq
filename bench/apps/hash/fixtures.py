#!/usr/bin/env python3
"""Create the qq-hash trees and stream their independent manifest references."""
import hashlib
import hmac
import os
import stat
import subprocess
import struct
import sys
import tempfile
import zlib
from pathlib import Path

KEY = b"qq-hash benchmark key"
BLOCK = 128 * 1024
SMALL_FILES = 20_000
LARGE_FILES = 8
LARGE_FILE_BYTES = 128 * 1024 * 1024
MANIFEST_UMASK = 0o077
MANIFEST_MODE = 0o600
PUBLISH_ERROR = b"could not publish manifest\n"


def seed_manifest(path, data):
    path.write_bytes(data)
    return path.lstat()


def manifest_matches(path, expected, previous=None, *, check_mode=True):
    current = path.lstat()
    return (stat.S_ISREG(current.st_mode) and (not check_mode or stat.S_IMODE(current.st_mode) == MANIFEST_MODE)
            and current.st_nlink == 1 and (previous is None or not os.path.samestat(previous, current))
            and path.read_bytes() == expected)


def require_directory(path):
    if not stat.S_ISDIR(path.lstat().st_mode):
        raise ValueError(f"expected a real directory at {path}")
    return path


def tree_entries(root):
    """Visit entries without following links or suppressing directory read errors."""
    pending = [root]
    while pending:
        with os.scandir(pending.pop()) as entries:
            for entry in entries:
                info = entry.stat(follow_symlinks=False)
                path = Path(entry.path)
                if stat.S_ISDIR(info.st_mode):
                    pending.append(path)
                yield os.fsencode(path.relative_to(root).as_posix()), path, info


def reference(root):
    """Return manifest, total input bytes, and file count using one bounded buffer."""
    require_directory(root)
    entries = sorted((name, path) for name, path, info in tree_entries(root) if stat.S_ISREG(info.st_mode))
    body = bytearray(b"QHASH001" + struct.pack("<I", len(entries)))
    total = 0
    block = bytearray(BLOCK)
    view = memoryview(block)
    for raw_name, path in entries:
        sha = hashlib.sha256()
        crc = 0
        size = 0
        with path.open("rb", buffering=0) as stream:
            while True:
                count = stream.readinto(block)
                if not count:
                    break
                chunk = view[:count]
                sha.update(chunk)
                crc = zlib.crc32(chunk, crc)
                size += count
        body.extend(struct.pack("<I", len(raw_name)))
        body.extend(raw_name)
        body.extend(struct.pack("<Q32sI", size, sha.digest(), crc))
        total += size
    body.extend(hmac.digest(KEY, body, "sha256"))
    return bytes(body), total, len(entries)


def create_small(root):
    for i in range(SMALL_FILES):
        name = f"dir-{i % 200:03}/file-{i:05}.bin"
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(hashlib.shake_256(f"qq-hash-small-{i}".encode()).digest(512))


def create_large(root):
    for i in range(LARGE_FILES):
        path = root / f"part-{i:02}.bin"
        with path.open("wb") as stream:
            for j in range(LARGE_FILE_BYTES // BLOCK):
                pattern = hashlib.shake_256(f"qq-hash-large-{i}-{j}".encode()).digest(BLOCK)
                stream.write(pattern)


def create_edge(root):
    records = {
        "empty": b"",
        "a/x": b"x",
        "a-b": b"-",
        "a.y": b".",
        "Ω/你好": b"utf8",
        "with space": b"space",
        "size-55": b"x" * 55,
        "size-56": b"x" * 56,
        "size-64": b"x" * 64,
        "size-128k": b"x" * BLOCK,
        "size-128k-plus": b"x" * (BLOCK + 1),
    }
    for name, data in records.items():
        path = root / name
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(data)
    (root / "empty-dir").mkdir()
    for name, target in (("to-file", "a/x"), ("to-dir", "a"), ("dangling", "absent")):
        (root / name).symlink_to(target)
    os.mkfifo(root / "pipe")


def check_batch_publication(work, command, modes, *, mismatch=AssertionError):
    """Check that a short final write preserves the previous manifest and a retry replaces it."""
    import resource
    import signal

    # The header and 512 records of 128 bytes put the last record in a second batch.
    root = work / "batches"
    root.mkdir()
    for i in range(512):
        (root / f"{i:080d}").touch()
    expected, _, _ = reference(root)

    def limit_output():
        # Make the last byte of the tag fail in write() while the process can still clean up.
        signal.signal(signal.SIGXFSZ, signal.SIG_IGN)
        limit = len(expected) - 1
        resource.setrlimit(resource.RLIMIT_FSIZE, (limit, limit))

    directory = work / "batch-output"
    directory.mkdir()
    target = directory / "manifest"
    for workers in (1, 2):
        for mode in modes:
            def run(limit=None):
                args = [*command, root.name, target.relative_to(work), str(workers), mode]
                done = subprocess.run(args, cwd=work, capture_output=True, timeout=20,
                                      umask=MANIFEST_UMASK, preexec_fn=limit)
                status, error = (1, PUBLISH_ERROR) if limit else (0, b"")
                if (done.returncode, done.stdout, done.stderr) != (status, b"", error):
                    label = f"hash batch {workers} {mode} expected exit {status} and stderr {error!r}"
                    raise mismatch(label, done.returncode, done.stdout, done.stderr)

            target.write_bytes(b"previous-manifest")
            with target.open("rb") as previous:
                before = os.fstat(previous.fileno())
                run(limit_output)
                if (not os.path.samestat(before, target.lstat()) or target.read_bytes() != b"previous-manifest"
                        or list(directory.iterdir()) != [target]):
                    raise AssertionError((workers, mode, "short write"))
                run()
                if not manifest_matches(target, expected, before) or list(directory.iterdir()) != [target]:
                    raise AssertionError((workers, mode, "batch publication"))


def check_release(work, binary, modes):
    """Check raw filename ordering and publication without preparing a comparison."""
    check_batch_publication(work, [binary], modes)
    root = work / "tree" / "edge"
    root.mkdir(parents=True)
    create_edge(root)
    for name in (b"raw-\x80", b"raw-\xff/file"):
        path = root / os.fsdecode(name)
        path.parent.mkdir(exist_ok=True)
        path.write_bytes(name)
    expected, _, _ = reference(root)
    output = work / "output"
    output.mkdir()
    target = output / "manifest"
    for workers in (1, 2, 64):
        for mode in modes:
            previous = seed_manifest(target, b"previous-manifest")
            done = subprocess.run([binary, root, target, str(workers), mode], capture_output=True,
                                  timeout=20, umask=MANIFEST_UMASK)
            if (done.returncode or done.stdout or done.stderr or not manifest_matches(target, expected, previous)
                    or list(output.iterdir()) != [target]):
                raise AssertionError((workers, mode, "manifest check failed", done.returncode, done.stderr))
    check_path_controls(work, {"qq": binary}, modes, root, expected)


def _check_output_node_controls(work, bins, modes, root, expected):
    with tempfile.TemporaryDirectory(prefix="output-node-controls-", dir=work) as td:
        directory = Path(td)
        dst = directory / "manifest"
        referent = directory / "referent"
        for name, binary in bins.items():
            for mode in modes:
                def run():
                    return subprocess.run([binary, root, dst, "1", mode],
                                          capture_output=True, timeout=20)

                def check_output(label):
                    done = run()
                    if (done.returncode or dst.is_symlink() or not dst.is_file() or
                            dst.read_bytes() != expected):
                        raise AssertionError((name, mode, label, done.returncode, done.stderr))
                    dst.unlink()

                dst.symlink_to(referent.name)
                check_output("dangling output symlink")
                if referent.exists() or referent.is_symlink():
                    raise AssertionError((name, mode, "dangling referent created"))

                os.mkfifo(dst, 0o600)
                before = dst.lstat()
                done = run()
                after = dst.lstat()
                if (done.returncode <= 0 or not stat.S_ISFIFO(after.st_mode) or
                        (after.st_dev, after.st_ino, after.st_mode) !=
                        (before.st_dev, before.st_ino, before.st_mode)):
                    raise AssertionError((name, mode, "FIFO destination changed or accepted",
                                          done.returncode, done.stderr))
                dst.unlink()
                if any(directory.iterdir()):
                    raise AssertionError((name, mode, "temporary output leaked"))


def check_path_controls(work, bins, modes, root, expected):
    _check_output_node_controls(work, bins, modes, root, expected)
    with tempfile.TemporaryDirectory(prefix="path-controls-", dir=work) as td:
        directory = Path(td)
        root_link = directory / "root-link"
        root_link.symlink_to(root, target_is_directory=True)
        (directory / "real").mkdir()
        victim = directory / "victim"
        victim.write_bytes(b"preserve-output")
        target = directory / "manifest"
        for name, binary in bins.items():
            for mode in modes:
                def check(src, dst, success):
                    done = subprocess.run([binary, src, dst, "1", mode], cwd=directory,
                                          capture_output=True, timeout=20, umask=MANIFEST_UMASK)
                    if (done.returncode < 0 or (done.returncode == 0) != success or
                            victim.read_bytes() != b"preserve-output"):
                        raise AssertionError((name, mode, src, dst, done.returncode, done.stderr))
                    if success:
                        if not manifest_matches(target, expected):
                            raise AssertionError((name, mode, dst, "incorrect manifest bytes or permissions"))
                        target.unlink()
                    if sorted(p.name for p in directory.iterdir()) != ["real", "root-link", "victim"]:
                        raise AssertionError((name, mode, src, dst, "unexpected file after publication"))

                for suffix in ("", "/", "///"):
                    check(str(root_link) + suffix, target, False)
                for spelling in ("", ".", "..", "victim/", "victim///", "missing/", "victim/.",
                                 "victim/..", "missing/../victim", "victim/../victim", "real"):
                    check(root, spelling, False)
                # A valid parent followed by .. must still work. Resolve parents in order.
                check(str(root) + "///", "real/../manifest", True)
                target.symlink_to(victim.name)
                check(root, target, True)
                os.link(victim, target)
                check(root, "manifest", True)

    if "go" in bins:
        _check_go_root_components(work, bins["go"], modes)


def _check_go_root_components(work, binary, modes):
    with tempfile.TemporaryDirectory(prefix="go-root-components-", dir=work) as td:
        directory = Path(td)
        (directory / "physical/inner").mkdir(parents=True)
        for parent, data in (("physical/tree", b"physical"), ("tree", b"lexical")):
            leaf = directory / parent / "nested/file"
            leaf.parent.mkdir(parents=True)
            leaf.write_bytes(data)
        (directory / "link").symlink_to("physical/inner", target_is_directory=True)
        expected, _, _ = reference(directory / "physical/tree")
        output = directory / "manifest"
        for mode in modes:
            done = subprocess.run([binary, "link/../tree", output, "1", mode], cwd=directory,
                                  capture_output=True, timeout=20)
            if done.returncode or not output.is_file() or output.read_bytes() != expected:
                raise AssertionError(("go", mode, "root components resolved out of order",
                                      done.returncode, done.stderr))
            output.unlink()


def check_worker_count(workers, files):
    if type(files) is not int or files < 0:
        raise ValueError("invalid prepared file count")
    if workers > files:
        raise ValueError(f"fixture has too few regular files for {workers} workers ({files} available)")


def check_worker_fallback(work, bins, run_binary, modes):
    """Check sparse trees and verify that the runner rejects reduced worker counts."""
    with tempfile.TemporaryDirectory(prefix="worker-fallback-", dir=work) as td:
        directory = Path(td)
        interposer = directory / "fail-create.c"
        library = directory / "fail-create.so"
        interposer.write_text(
            "#include <dlfcn.h>\n#include <errno.h>\n#include <pthread.h>\n"
            "#include <stdlib.h>\n"
            "int pthread_create(pthread_t *thread, const pthread_attr_t *attr, "
            "void *(*start)(void *), void *arg) {\n"
            "    static int calls;\n"
            "    int (*real_create)(pthread_t *, const pthread_attr_t *, "
            "void *(*)(void *), void *) = dlsym(RTLD_NEXT, \"pthread_create\");\n"
            "    const char *text = getenv(\"QQ_HASH_FAIL_CREATE_AT\");\n"
            "    if (text && ++calls == atoi(text)) return EAGAIN;\n"
            "    return real_create(thread, attr, start, arg);\n}\n")
        subprocess.run(["clang", "-shared", "-fPIC", "-O2", "-Wall", "-Wextra",
                        "-Werror", interposer, "-ldl", "-pthread", "-o", library], check=True)
        roots = {"empty": directory / "empty", "three": directory / "three"}
        (roots["empty"] / "empty-dir").mkdir(parents=True)
        roots["three"].mkdir()
        for name, data in (("a", b"a"), ("b", b"bb"), ("c", b"ccc")):
            (roots["three"] / name).write_bytes(data)
        entries = ["empty", "empty.manifest", "fail-create.c", "fail-create.so",
                   "three", "three.manifest"]
        for label in roots:
            (directory / f"{label}.manifest").write_bytes(b"previous-manifest")

        def fail_create_at(at):
            env = os.environ.copy()
            old_preload = env.get("LD_PRELOAD")
            # The loader splits on spaces and colons, either of which can occur in work.
            local = str(library.relative_to(work))
            env["LD_PRELOAD"] = local + (":" + old_preload if old_preload else "")
            env["QQ_HASH_FAIL_CREATE_AT"] = str(at)
            return env

        def check_manifest(dst, expected, label, mode):
            if dst.read_bytes() != expected or sorted(p.name for p in directory.iterdir()) != entries:
                raise AssertionError((label, mode, "manifest mismatch or temporary leak"))

        for label, root in roots.items():
            expected = reference(root)[0]
            dst = directory / f"{label}.manifest"
            for mode in modes:
                dst.write_bytes(b"previous-manifest")
                try:
                    run_binary(work, bins["c"], root, dst, 64, mode, timeout=20)
                except RuntimeError as error:
                    if str(error).count("fewer hash workers available than requested") != 1:
                        raise
                else:
                    raise AssertionError((label, mode, "reduced worker count was accepted"))
                check_manifest(dst, expected, label, mode)
                dst.write_bytes(b"previous-manifest")
                # The calling thread handles one partition. Only nonempty partitions need workers.
                env = fail_create_at(1 if label == "empty" else 3)
                run_binary(work, bins["qq"], root, dst, 64, mode, timeout=20, env=env)
                check_manifest(dst, expected, label, mode)
        for fail_at in (1, 2):
            expected = reference(roots["three"])[0]
            dst = directory / "three.manifest"
            env = fail_create_at(fail_at)
            for mode in modes:
                dst.write_bytes(b"previous-manifest")
                try:
                    run_binary(work, bins["c"], roots["three"], dst, 3, mode, timeout=20, env=env)
                except RuntimeError as error:
                    if str(error).count("fewer hash workers available than requested") != 1:
                        raise
                else:
                    raise AssertionError((fail_at, mode, "failed thread creation was accepted"))
                check_manifest(dst, expected, fail_at, mode)

                if fail_at == 2:
                    dst.write_bytes(b"previous-manifest")
                    try:
                        run_binary(work, bins["qq"], roots["three"], dst, 64, mode, timeout=20, env=env)
                    except RuntimeError as error:
                        if "could not publish manifest" not in str(error):
                            raise
                    else:
                        raise AssertionError((mode, "qq did not attempt a second worker"))
                    check_manifest(dst, b"previous-manifest", "qq worker failure", mode)


DEFAULT_VARIANTS = ("small", "large", "edge")
LINUX_VARIANTS = ("linux", "linux-all")
EXPECTED = {
    "small": dict(
        files=20000, input_bytes=10240000, manifest_bytes=1400044,
        content_sha256="fede0e36a19eb1d5ccb133d042a76aea8e8e11510daaf70b4b969d09947a290a",
        manifest_sha256="0c07e414e448397c6b22bac41a995e11e3ca9810f9c47f2425c632c8c8505986",
    ),
    "large": dict(
        files=8, input_bytes=1073741824, manifest_bytes=516,
        content_sha256="5d52a18d6f02c5d65245b0bab57852cc61b059a946174cda6ed70c838ef5c372",
        manifest_sha256="04cb36b909997c83081ce591ccc1e1c3a674c7214d5fee5f979ca3baf6a72374",
    ),
    "edge": dict(
        files=11, input_bytes=262332, manifest_bytes=649,
        content_sha256="6f23cb54a3262daab40ab76e2985291d580d52d934e524bd60f9361bd9e19fa8",
        manifest_sha256="b99055ad56bd38daad1c4ec9303b7dfbe5954a8ce0aa00ab791276edf9b5ee3a",
    ),
    # The Linux 6.12 search projection includes both ignore files.
    "linux": dict(
        files=70553, input_bytes=1404213646, manifest_bytes=5958497,
        content_sha256="41f91f41f0586e3ddb8415f9b1fcd98eeb8d16387bb33ea2e92c41bb9c6ccda2",
        manifest_sha256="28af7a28a8d64e288025fc2f926ae1167511bf646836ca0a43b5b09e38b4b1f9",
    ),
    # All regular files in Linux 6.12, including hidden and binary files.
    "linux-all": dict(
        files=86618, input_bytes=1476498481, manifest_bytes=7482232,
        content_sha256="14df67e6628363f571f93b73e0b84e73a18ddd3e73a6fe09970c4118f10777a1",
        manifest_sha256="8bb3762a9be16ab4826b3eb873360e4aec3acaae8fa3b20932a02a8e1cc4d10e",
    ),
}


def prepared_fixture(fixtures, variant):
    fixture = fixtures.get(variant)
    expected = EXPECTED[variant]
    if not isinstance(fixture, dict) or any(
            type(fixture.get(k)) is not type(v) or fixture[k] != v for k, v in expected.items()):
        if variant in LINUX_VARIANTS:
            raise ValueError(f"Expected the Linux 6.12 search tree. Prepare with --{variant}-archive")
        raise ValueError(f"Unexpected prepared fixture for {variant}. Run prepare again.")
    return fixture


def prepare(work, variants=DEFAULT_VARIANTS, *, linux_archive=None, linux_all_archive=None):
    from hash_report import tree_metadata
    creators = dict(small=create_small, large=create_large, edge=create_edge)
    tree = work / "tree"
    tree.mkdir(parents=True, exist_ok=True)
    require_directory(tree)
    selected = None
    if linux_archive is not None or linux_all_archive is not None:
        from apps.rg.fixtures import extract
        if linux_all_archive is None:
            selected = "linux"
            extract(tree, linux_archive)
        else:
            if linux_archive is not None:
                raise ValueError("Choose one Linux archive projection")
            selected = "linux-all"
            extract(tree, linux_all_archive, selected)
            (tree / "linux").rename(tree / selected)
        variants = (selected, *variants)
    result = {}
    for variant in variants:
        root = tree / variant
        if variant in creators:
            root.mkdir()
            creators[variant](root)
        elif variant != selected:
            raise ValueError("unknown fixture variant " + variant)
        manifest, total, count = reference(root)
        expected = work / "reference" / f"{variant}.manifest"
        expected.parent.mkdir(parents=True, exist_ok=True)
        expected.write_bytes(manifest)
        sha = hashlib.sha256(manifest).hexdigest()
        result[variant] = dict(tree_metadata(root), manifest_sha256=sha, manifest_bytes=len(manifest))
        prepared_fixture(result, variant)
        print(f"{variant} files={count} bytes={total} manifest_sha256={sha}", flush=True)
    return result


if __name__ == "__main__":
    if len(sys.argv) < 2:
        raise SystemExit("usage: fixtures.py WORK [small large edge ...]")
    prepare(Path(sys.argv[1]).resolve(), sys.argv[2:] or DEFAULT_VARIANTS)
