#!/usr/bin/env python3
"""Check atomic output, streaming compression, extraction and multi-member verification."""

from __future__ import annotations

import argparse
import gzip
import os
import pathlib
import random
import shutil
import stat
import subprocess
import sys
import tempfile
import zlib

ROOT = pathlib.Path(__file__).resolve().parents[3]
APP = pathlib.Path(__file__).resolve().with_name("main.qq")
STREAM_ADDRESS_SPACE = 32 << 20

sys.path.insert(0, str(ROOT / "bench"))
from apps.gzip.pipe_checks import check_open_pipe, write_fragments
from verify_receipts import build_probe, replay_receipt, verified_wasm


def run(binary, source, output, env, level=None):
    command = [str(binary), str(source), str(output)]
    if level is not None:
        command.append(level)
    return subprocess.run(command, capture_output=True, text=True, env=env)


def decode_single_member(data: bytes) -> bytes:
    decoder = zlib.decompressobj(31)
    decoded = decoder.decompress(data) + decoder.flush()
    if not decoder.eof or decoder.unused_data or decoder.unconsumed_tail:
        raise AssertionError("qq-gzip output was not exactly one complete member")
    return decoded


def check_descriptor_input(binary, root, env):
    source = "/proc/self/fd/0"
    if not pathlib.Path("/proc/self/fd").is_dir():
        return
    output = root / "fd.gz"
    plain = b"from a pipe\n" * 8192
    command = [binary, source, output]
    piped = subprocess.run(command, input=plain, capture_output=True, env=env, timeout=30)
    if piped.returncode or piped.stdout or piped.stderr or decode_single_member(output.read_bytes()) != plain:
        raise AssertionError(f"pipe descriptor input failed: {piped.stderr!r}")
    with tempfile.TemporaryFile(dir=root) as unlinked:
        unlinked.write(output.read_bytes())
        unlinked.seek(0)
        decoded = root / "fd-plain"
        result = subprocess.run([binary, "-d", source, decoded], stdin=unlinked,
                                capture_output=True, env=env, timeout=30)
        if result.returncode or result.stdout or result.stderr or decoded.read_bytes() != plain:
            raise AssertionError(f"unlinked descriptor input failed: {result.stderr!r}")
    # Both spellings can refer to the destination itself after shell redirection.
    before = output.read_bytes()
    for name in (source, "-"):
        for args in ([name, output], ["-d", name, output]):
            with output.open("rb") as regular:
                alias = subprocess.run([binary, *args], stdin=regular, capture_output=True, env=env, timeout=30)
                if (alias.returncode != 1 or b"output aliases input" not in alias.stderr
                        or regular.tell() or output.read_bytes() != before):
                    raise AssertionError(f"regular file descriptor alias accepted: {args}")


def check_redirected_input(binary, root, env):
    original = gzip.compress(b"redirected input", mtime=0)
    archive, other = root / "redirect.gz", root / "redirect.gz (deleted)"
    archive.write_bytes(original)
    with archive.open("rb") as source:
        # Restore the same inode under its old name without restoring the original directory entry.
        link = root / "replacement"
        os.link(archive, link)
        archive.unlink()
        link.replace(archive)
        for shadow in (False, True):
            if shadow:
                other.write_bytes(b"unrelated")
            entries = set(root.iterdir())
            for args in (["-", archive], ["-d", "-", archive]):
                done = subprocess.run([binary, *args], stdin=source, capture_output=True, env=env, timeout=30)
                if (done.returncode != 1 or done.stdout or done.stderr != b"qq-gzip: output aliases input\n"
                        or source.tell() or not os.path.samestat(os.fstat(source.fileno()), archive.stat())
                        or archive.read_bytes() != original or set(root.iterdir()) != entries
                        or (shadow and other.read_bytes() != b"unrelated")):
                    raise AssertionError(f"redirected input alias accepted: {args}")
        # Replacing a distinct destination does not require permission to read it.
        other.chmod(0)
        done = subprocess.run([binary, "-d", "-", other], stdin=source, capture_output=True, env=env, timeout=30)
        if done.returncode or done.stdout or done.stderr or stat.S_IMODE(other.stat().st_mode):
            raise AssertionError(f"distinct redirected output failed: {done}")
        other.chmod(0o600)
        if other.read_bytes() != b"redirected input" or archive.read_bytes() != original:
            raise AssertionError("distinct output changed the input or decoded bytes")


def check_short_reads(binary, root, env):
    boundary = 65535
    plain = (bytes(range(256)) * 257)[:boundary + 2]
    source = root / "fragmented.bin"
    source.write_bytes(plain)
    named = subprocess.run([binary, source, "-", "6"], capture_output=True, env=env, timeout=30, check=True)

    # The last three-byte fragment crosses the encoder block boundary.
    offsets = (*range(0, boundary - 1, 4096), boundary - 1, len(plain))
    with tempfile.TemporaryFile() as output, tempfile.TemporaryFile() as diagnostics:
        with subprocess.Popen([binary, "-", "-", "6"], stdin=subprocess.PIPE, stdout=output,
                              stderr=diagnostics, env=env, pipesize=1, bufsize=0) as child:
            try:
                with child.stdin as pipe:
                    write_fragments(pipe, (plain[a:b] for a, b in zip(offsets, offsets[1:])))
                status = child.wait(timeout=30)
            except BaseException:
                child.kill()
                raise
        output.seek(0)
        diagnostics.seek(0)
        encoded, error = output.read(), diagnostics.read()
    if status or error or named.stderr or encoded != named.stdout or decode_single_member(encoded) != plain:
        raise AssertionError(f"fragmented stdin compression failed: {status} {error!r} {named.stderr!r}")


def set_stream_address_space_limit():
    import resource

    resource.setrlimit(resource.RLIMIT_AS, (STREAM_ADDRESS_SPACE, STREAM_ADDRESS_SPACE))


def check_bounded_compression(binary, root, env):
    # Both the input and its archive must exceed the child's entire address space.
    source, archive = (root / name for name in ("bounded-input", "bounded-output.gz"))
    chunk = 1 << 20
    rng = random.Random(0)
    with source.open("xb") as plain:
        for _ in range(STREAM_ADDRESS_SPACE // chunk + 1):
            plain.write(rng.randbytes(chunk))
    done = subprocess.run([binary, source, archive, "6"], capture_output=True, env=env, timeout=60,
                          preexec_fn=set_stream_address_space_limit)
    if done.returncode or done.stdout or done.stderr:
        raise AssertionError(f"bounded compression failed: {done}")
    if archive.stat().st_size <= STREAM_ADDRESS_SPACE:
        raise AssertionError("compression fixture no longer bounds output buffering")
    with source.open("rb") as plain, gzip.open(archive, "rb") as decoded:
        while block := plain.read(chunk):
            if decoded.read(len(block)) != block:
                raise AssertionError("bounded compression changed the decoded bytes")
        if decoded.read(1):
            raise AssertionError("bounded compression added decoded bytes")


def check_streaming(binary, source, block, env):
    # Both files exceed the child's entire address space. Stored members also cross read boundaries.
    count = STREAM_ADDRESS_SPACE // len(block) + 1
    member = gzip.compress(block, compresslevel=0, mtime=0)
    with source.open("wb") as out:
        for _ in range(count):
            out.write(member)

    target = source.with_name("plain")
    done = subprocess.run([binary, "-d", source, target, str(count * len(block))],
                          capture_output=True, env=env, preexec_fn=set_stream_address_space_limit)
    if done.returncode or done.stdout or done.stderr:
        raise AssertionError(f"bounded extraction failed: {done}")
    with target.open("rb") as plain:
        if any(plain.read(len(block)) != block for _ in range(count)) or plain.read(1):
            raise AssertionError("bounded extraction changed the decoded bytes")


def check_output_modes(binary, root, env):
    if os.name != "posix":
        return
    plain = b"previous access permissions\n" * 8
    source, archive, output = (root / name for name in ("source", "archive.gz", "output"))
    root.mkdir()
    source.write_bytes(plain)
    archive.write_bytes(gzip.compress(plain, mtime=0))
    for mode, mask in ((None, 0o022), (0o600, 0o022), (0o640, 0o077), (0o750, 0o022), (0, 0o022)):
        requested = 0o644 if mode is None else mode
        probe = root / "mode-probe"
        # A directory's default ACL can affect creation instead of umask alone.
        original_mask = os.umask(mask)
        try:
            os.close(os.open(probe, os.O_CREAT | os.O_EXCL | os.O_WRONLY, requested))
        finally:
            os.umask(original_mask)
        expected_mode = 0 if requested == 0 else stat.S_IMODE(probe.stat().st_mode)
        probe.unlink()
        for decode in (False, True):
            if mode is not None:
                output.write_bytes(b"previous")
                output.chmod(mode)
            command = [binary, "-d", archive, output] if decode else [binary, source, output]
            done = subprocess.run(command, capture_output=True, env=env, umask=mask)
            if done.returncode or done.stdout or done.stderr:
                raise AssertionError(f"output mode case failed: {done}")
            mode_now = stat.S_IMODE(output.stat().st_mode)
            if mode_now != expected_mode:
                raise AssertionError(f"output mode {mode_now:#05o}, expected {expected_mode:#05o}: {command[1:]}")
            output.chmod(0o600)
            data = output.read_bytes()
            if (data if decode else decode_single_member(data)) != plain:
                raise AssertionError("permission handling changed the output bytes")
            output.unlink()
            if set(root.iterdir()) != {source, archive}:
                raise AssertionError("permission handling left a staged file")


def check_stdout_aliases(command, root, env=None):
    from direct_host import OutputMismatch, require_output

    # A named output replaces a hard link. Appending to stdout writes the original file.
    archive, link = root / "redirect.gz", root / "redirect-link.gz"
    prefix = gzip.compress(b"skip", mtime=0)
    plain = b"redirected input"
    original = prefix + gzip.compress(plain, mtime=0)
    archive.write_bytes(original)
    os.link(archive, link)
    with archive.open("rb") as source, archive.open("ab") as output:
        for name in (link.name, "-"):
            if name == "-":
                # Only the open descriptors identify the input after both names disappear.
                archive.unlink()
                link.unlink()
                source.seek(len(prefix))
            for args in ([name, "-"], ["-d", name, "-"]):
                offset = source.tell()
                stdin = source if name == "-" else subprocess.DEVNULL
                done = subprocess.run([*command, *args], stdin=stdin, stdout=output, stderr=subprocess.PIPE,
                                      cwd=root, env=env, timeout=30)
                if done.returncode != 1 or done.stderr != b"qq-gzip: output aliases input\n":
                    raise OutputMismatch(f"stdout alias {args}", done.returncode, b"", done.stderr)
                if source.tell() != offset:
                    raise AssertionError(f"stdout alias consumed input: {args}")
        source.seek(0)
        if source.read() != original:
            raise AssertionError("stdout alias changed the input")
        # A distinct output must succeed from the caller's current offset.
        source.seek(len(prefix))
        with (root / "independent").open("w+b") as target:
            done = subprocess.run([*command, "-d", "-", "-"], stdin=source, stdout=target, stderr=subprocess.PIPE,
                                  cwd=root, env=env, timeout=30)
            target.seek(0)
            require_output("redirected extraction", done.returncode, target.read(), done.stderr, plain)


def check_linked_output(binary, root, env):
    physical = root / "physical"
    nested = physical / "nested"
    nested.mkdir(parents=True)
    link = root / "linked"
    link.symlink_to(nested, target_is_directory=True)
    plain = b"linked output parent\x00\xff" * 257
    source = physical / "input"
    source.write_bytes(plain)
    archive = physical / "archive.gz"
    done = run(binary, source, link / ".." / archive.name, env)
    if done.returncode or done.stdout or done.stderr or decode_single_member(archive.read_bytes()) != plain:
        raise AssertionError(f"compression through a linked parent failed: {done.stderr}")

    output = nested / "output"
    previous = b"previous output"
    output.write_bytes(previous)
    done = subprocess.run([binary, "-d", archive, link / output.name], capture_output=True, env=env, timeout=20)
    if done.returncode or done.stdout or done.stderr or output.read_bytes() != plain:
        raise AssertionError(f"extraction through a linked parent failed: {done.stderr!r}")

    final_link = nested / "output-link"
    final_link.symlink_to(output.name)
    for target in (link / ".." / source.name, link / final_link.name, f"{link}/trailing/"):
        done = run(binary, source, target, env)
        if done.returncode != 1 or done.stdout or not done.stderr or source.read_bytes() != plain:
            raise AssertionError(f"invalid linked destination accepted: {target}: {done.stderr}")
    if (not final_link.is_symlink() or os.readlink(final_link) != output.name
            or final_link.read_bytes() != plain):
        raise AssertionError("the final symlink or its referent changed")

    output.write_bytes(previous)
    archive.write_bytes(archive.read_bytes()[:-3])
    done = subprocess.run([binary, "-d", archive, link / output.name], capture_output=True, env=env, timeout=20)
    if done.returncode != 1 or done.stdout or not done.stderr or output.read_bytes() != previous:
        raise AssertionError(f"failed extraction changed the published file: {done.stderr!r}")
    if set(root.iterdir()) != {physical, link} or set(physical.iterdir()) != {nested, source, archive}:
        raise AssertionError("compression through a linked parent wrote to the wrong directory")
    if set(nested.iterdir()) != {output, final_link}:
        raise AssertionError("linked output handling left a staged file")
    check_redirected_input(binary, root, env)
    check_redirected_input(binary, link, env)


def check_wasi(qq, wasmtime, binary, root, env):
    module = root / "stream.wasm"
    cmd = [qq, "build", "-t", "wasm32-wasi", "--release", "--verify-output", "--receipt", "-",
           APP.with_name("stream.qq"), "-o", module]
    receipt = subprocess.run(cmd, stdout=subprocess.PIPE, env=env, cwd=ROOT, check=True, timeout=60)
    verified_wasm(receipt.stdout, module, "wasm32-wasi", True)

    def stream(args, data, status=0, error=b"", *, files=False):
        preopen = ["--dir=.::/"] if files else []
        result = subprocess.run([wasmtime, "run", *preopen, module, *args], input=data,
                                cwd=root, capture_output=True, env=env, timeout=30)
        if result.returncode != status or error not in result.stderr or (not error and result.stderr):
            raise AssertionError((args, result.returncode, result.stderr))
        return result.stdout

    plain = b"\0\x1a\r\n" + bytes(range(256)) * 513
    encoded = stream(["-", "-", "6"], plain)
    native = subprocess.run([binary, "-", "-", "6"], input=plain, cwd=root, capture_output=True,
                            env=env, check=True, timeout=30)
    if decode_single_member(encoded) != plain or encoded != native.stdout:
        raise AssertionError("WASI compression differs from the native stream")
    joined = encoded + gzip.compress(b"tail", mtime=0)
    (root / "stream.gz").write_bytes(joined)
    if stream(["-d", "stream.gz", "-", str(len(plain) + 4)], b"", files=True) != plain + b"tail":
        raise AssertionError("WASI extraction differs across members")
    if (stream(["-t", "-"], joined)
            or stream(["-t", "-", str(len(plain))], joined, 1, b"byte limit exceeded")
            or stream(["-t", "-"], joined[:-1], 1, b"invalid gzip")
            or stream(["-", "out.gz"], plain, 2, b"use - for output", files=True) or (root / "out.gz").exists()):
        raise AssertionError("WASI verification or rejected output wrote data")


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--qq-bin", default=str(ROOT / "bin" / "qq"))
    parser.add_argument("--verify-output", action="store_true",
                        help="Verify and replay the receipt for the direct x86-64 Linux executable")
    parser.add_argument("--wasmtime", help="Also check the stream command with this Wasmtime executable")
    args = parser.parse_args()
    qq = pathlib.Path(args.qq_bin).resolve()
    if not qq.is_file():
        parser.error(f"qq compiler not found at {qq}")
    if args.wasmtime is not None:
        executable = shutil.which(args.wasmtime)
        if executable is None:
            parser.error(f"Wasmtime executable not found at {args.wasmtime}")
        args.wasmtime = pathlib.Path(executable).resolve()
    child_env = {"PATH": os.environ.get("PATH", os.defpath), "QQ_STD": str(ROOT / "std"), "QQ_NO_CACHE": "1"}
    if os.environ.get("CARGO_TARGET_DIR"):
        child_env["CARGO_TARGET_DIR"] = os.environ["CARGO_TARGET_DIR"]
    with tempfile.TemporaryDirectory(prefix="qq-gzip-cli-") as tmp:
        root = pathlib.Path(tmp).resolve()
        child_env["TMPDIR"] = str(root)
        binary = root / "qq-gzip"
        if args.verify_output:
            probe = build_probe(qq, ROOT, root, child_env, direct=True)
            replay_receipt(qq, probe, "x86_64-linux", APP, binary, child_env, cwd=ROOT)
        else:
            build = subprocess.run([qq, "build", "--release", APP, "-o", binary],
                                   capture_output=True, text=True, env=child_env, timeout=60)
            if build.returncode:
                raise RuntimeError(build.stderr or build.stdout)
        if args.wasmtime:
            check_wasi(qq, args.wasmtime, binary, root, child_env)
        check_output_modes(binary, root / "modes", child_env)
        if sys.platform in ("linux", "darwin"):
            check_linked_output(binary, root / "links", child_env)
            check_stdout_aliases([binary], root, child_env)
        source = root / "input.bin"
        original = b"qq-gzip alias protection regression\n" * 5000
        source.write_bytes(original)
        aliases = {"same path": source, "hard link": root / "hard-link.bin", "symlink": root / "symbolic-link.bin"}
        for label, alias in aliases.items():
            if label == "hard link":
                os.link(source, alias)
            elif label == "symlink":
                os.symlink(source, alias)
            result = run(binary, source, alias, child_env)
            if label == "hard link":
                if (result.returncode or source.read_bytes() != original or
                        gzip.decompress(alias.read_bytes()) != original or os.path.samefile(source, alias)):
                    raise AssertionError(f"hard-link output did not preserve input safely: {result.stderr}")
            elif result.returncode == 0 or source.read_bytes() != original or alias.read_bytes() != original:
                raise AssertionError(f"{label} alias was not rejected safely: {result.stderr}")
            if alias != source:
                alias.unlink()
        for level in ("1", "6", "9"):
            output = root / f"output-{level}.gz"
            result = run(binary, source, output, child_env, level)
            encoded = output.read_bytes()
            if result.returncode or decode_single_member(encoded) != original:
                raise AssertionError(f"level {level} output failed: {result.stderr}")
            if (encoded[10] & 0x06) != 0x04:
                raise AssertionError(f"level {level} did not start with a dynamic DEFLATE block")
        pipe_bytes = b"\x00\r\n\x1a\xff" + bytes(range(256)) * 384
        pipe_output = root / "pipe.gz"
        piped = subprocess.run([binary, "-", pipe_output], input=pipe_bytes, capture_output=True, env=child_env)
        if (piped.returncode or piped.stdout or piped.stderr
                or decode_single_member(pipe_output.read_bytes()) != pipe_bytes):
            raise AssertionError(f"stdin compression failed: {piped}")
        files = set(root.iterdir())
        stdout = subprocess.run([binary, "-", "-"], cwd=root, input=pipe_bytes, capture_output=True, env=child_env)
        if stdout.returncode or stdout.stderr or stdout.stdout != pipe_output.read_bytes():
            raise AssertionError(f"stdout compression failed: {stdout.returncode} {stdout.stderr!r}")
        named = subprocess.run([binary, source, "-"], cwd=root, capture_output=True, env=child_env)
        if named.returncode or named.stderr or named.stdout != (root / "output-6.gz").read_bytes():
            raise AssertionError(f"named input to stdout failed: {named.returncode} {named.stderr!r}")
        if set(root.iterdir()) != files:
            raise AssertionError("compression to stdout created a file")
        joined = root / "joined.gz"
        first = (root / "output-6.gz").read_bytes()
        last = gzip.compress(original, mtime=0)
        joined.write_bytes(first + gzip.compress(b"", mtime=0) + last)
        total = 2 * len(original)

        def test_members(status, *args, data=None):
            source = joined if data is None else "-"
            done = subprocess.run([binary, "-t", source, *args], input=data, capture_output=True, env=child_env)
            if done.returncode != status or done.stdout or bool(done.stderr) != bool(status):
                raise AssertionError(f"expected status {status} and diagnostics only on failure, got {done}")

        def extract(status, *limits, data=None):
            output = root / "plain"
            output.write_bytes(b"previous")
            files = set(root.iterdir())
            source = joined if data is None else "-"
            done = subprocess.run([binary, "-d", source, output, *limits], input=data,
                                  capture_output=True, env=child_env)
            if done.returncode != status or done.stdout or bool(done.stderr) != bool(status):
                raise AssertionError(f"unexpected extraction result {done}")
            expected = b"previous" if status else gzip.decompress(joined.read_bytes() if data is None else data)
            if output.read_bytes() != expected or set(root.iterdir()) != files:
                raise AssertionError("extraction changed the wrong bytes or left a staging file")

        test_members(0)
        test_members(0, str(total))
        test_members(1, str(total - 1))
        test_members(0, str(total), data=joined.read_bytes())
        test_members(1, str(total - 1), data=joined.read_bytes())
        test_members(2, "18446744073709551616")
        extract(0)
        extract(0, str(total))
        extract(1, str(total - 1))
        extract(2, "18446744073709551616")
        pipe_members = gzip.compress(pipe_bytes, compresslevel=0, mtime=0) + last
        pipe_total = len(pipe_bytes) + len(original)
        extract(0, str(pipe_total), data=pipe_members)
        extract(1, str(pipe_total - 1), data=pipe_members)
        extract(1, data=pipe_members[:-1])
        files = set(root.iterdir())
        full = pipe_bytes + original
        broken_crc = pipe_members[:-8] + bytes([pipe_members[-8] ^ 1]) + pipe_members[-7:]
        for data, limit, status in ((pipe_members, pipe_total, 0), (pipe_members, pipe_total - 1, 1),
                                    (pipe_members[:-1], pipe_total, 1), (broken_crc, pipe_total, 1)):
            result = subprocess.run([binary, "-d", "-", "-", str(limit)], cwd=root, input=data,
                                    capture_output=True, env=child_env)
            if result.returncode != status or bool(result.stderr) != bool(status):
                raise AssertionError(f"unexpected stdout extraction result: {result.returncode} {result.stderr!r}")
            expected = full if status == 0 else full[:len(result.stdout)]
            if result.stdout != expected or not result.stdout.startswith(pipe_bytes):
                raise AssertionError("stdout extraction emitted the wrong bytes")
        if set(root.iterdir()) != files:
            raise AssertionError("extraction to stdout created a file")
        if sys.platform == "linux":
            with open("/dev/full", "wb") as full_device:
                failed = subprocess.run([binary, "-d", "-", "-"], cwd=root, input=pipe_members,
                                        stdout=full_device, stderr=subprocess.PIPE, env=child_env)
            if failed.returncode != 1 or b"write failed" not in failed.stderr:
                raise AssertionError(f"stdout write failure was lost: {failed}")
        before = joined.read_bytes()
        same = subprocess.run([binary, "-d", joined, joined], capture_output=True, env=child_env)
        if same.returncode != 1 or joined.read_bytes() != before:
            raise AssertionError("extraction accepted a same-path alias")
        damaged = bytearray(before)
        damaged[-8] ^= 1
        joined.write_bytes(damaged)
        test_members(1)
        extract(1)
        extract(1, data=damaged)
        if joined.read_bytes() != damaged:
            raise AssertionError("verification changed its input")
        joined.write_bytes(gzip.compress(b"", mtime=0))
        extract(0, "0")
        if sys.platform == "linux":
            check_descriptor_input(binary, root, child_env)
            check_short_reads(binary, root, child_env)
            check_open_pipe(binary, root, child_env)
            check_bounded_compression(binary, root, child_env)
            check_streaming(binary, joined, original, child_env)
        bad = run(binary, source, root / "bad-level.gz", child_env, "2")
        if bad.returncode == 0:
            raise AssertionError("unsupported compression level was accepted")
    if args.wasmtime:
        print("qq-gzip WASI streaming checks PASS")
    if args.verify_output:
        print("qq-gzip direct x86-64 executable verified")
    print("qq-gzip alias, compression, extraction and streaming verification checks PASS")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
