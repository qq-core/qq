#!/usr/bin/env python3
"""Verify release x64 conditional moves for disjoint counters and gzip bounds."""
import argparse
import gzip
import os
import random
import string
import subprocess
import tempfile
from pathlib import Path

from direct_host import direct_runner, verified_artifact
from mir_driver import check_tests
from verify_output import PROBE_QQ, elf64_test_image, pe64_text_image, run_probe

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """\
import std/gzip_enc
import std/io
import std/os

main() int uses io alloc:
    use z = gzip_enc.compress_str(os.argv(1)) !_: return 1
    io.print(z.as_str())
    0
"""


LITERAL_PROGRAM = """\
import std/gzip_enc
import std/io

main() uint uses io alloc:
    z = gzip_enc.compress_str("hello world") !_: return 1
    io.println(f"{z.len}")
    0
"""


def check_debug_frames(probe, work):
    def elf(name, code, error=None):
        run_probe(probe, "x86_64-linux", elf64_test_image(code, 62), work, name, error)

    # Two separate loads supply the compared value and the selected value.
    # The intervening constant becomes the default arm and overwrites RAX.
    bad = "untracked indexed stack write"
    entry = bytes.fromhex("55 48 89 e5 48 83 ec 48 48 89 75 f8")
    loads = bytes.fromhex("4c 8b 55 f8 41 bb 07 00 00 00 48 8b 45 f8")
    select = bytes.fromhex("48 83 f8 07 4c 89 d8 49 0f 42 c2")
    store = bytes.fromhex("48 89 54 c5 c0 c9 c3")
    elf("repeat", entry + loads + select + store)
    stack = bytes.fromhex("4c 8b 54 24 40 41 bb 07 00 00 00 48 8b 44 24 40")
    elf("repeat_rsp", entry + stack + select + store)
    for name, changed in (
        ("slot", loads[:-1] + b"\xf0"),
        ("width", loads[:10] + loads[11:]),
        ("indexed", loads[:10] + bytes.fromhex("48 8b 44 0d f8")),
        ("base", loads[:10] + bytes.fromhex("48 8b 44 24 f8")),
        ("clobber", loads.replace(b"\xbb", b"\xba")),
        ("intervening_store", loads[:10] + bytes.fromhex("88 55 f8") + loads[10:]),
        ("join", bytes.fromhex("74 04") + loads),
    ):
        elf(name, entry + changed + select + store, bad)

    # The callee gets the local's address in RDI. A store through RSI may
    # also change the local. Only a later spill gives the reload a new bound.
    local = bytes.fromhex("48 8d 7d f8")
    spill = bytes.fromhex("48 c7 45 f8 07 00 00 00")
    reload_store = bytes.fromhex("48 8b 45 f8") + store
    for name, effect in (("call", b"\xff\xd1"), ("pointer_store", b"\x48\x89\x16")):
        elf(f"spill_before_{name}", entry + local + spill + effect + reload_store, bad)
        elf(f"spill_after_{name}", entry + local + effect + spill + reload_store)
    elf("separate_spill", entry + spill + bytes.fromhex("48 89 55 f0") + reload_store)

    # Call a leaf that returns min(RDI, RSI) with one bounded argument.
    select_min = bytes.fromhex(
        "4c 8b 55 f8 4c 8b 5d f0 48 8b 45 f8 48 8b 4d f0 "
        "48 39 c8 4c 89 d8 49 0f 42 c2 c9 c3"
    )
    leaf = bytes.fromhex("55 48 89 e5 48 83 ec 10 0f 1f 00 48 89 7d f8 48 89 75 f0") + select_min
    call = b"\xe8" + len(store).to_bytes(4, "little")
    caller = entry + bytes.fromhex("be 07 00 00 00") + call + store
    elf("umin", caller + leaf)
    elf("umin_first", entry + bytes.fromhex("bf 07 00 00 00") + call + store + leaf)
    elf("unbounded", entry + call + store + leaf, bad)
    for name, before, after in (
        ("signed", "0f 42", "0f 4c"),
        ("narrow_cmp", "48 39 c8", "40 39 c8"),
        ("narrow_mov", "4c 89 d8", "44 89 d8"),
        ("narrow_pick", "49 0f 42", "41 0f 42"),
        ("overwritten", "49 0f 42 c2", "48 0f 42 c0"),
        ("destination", "0f 42 c2", "0f 42 ca"),
        ("maximum", "0f 42", "0f 47"),
        ("overlap", "75 f0", "75 f1"),
        ("wrong_arm", "89 d8", "89 d0"),
        ("wrong_source", "55 f8", "55 f0"),
        ("partial", "4c 8b 55", "44 8b 55"),
        ("redefine", "0f 1f 00", "48 31 f6"),
    ):
        altered = leaf.replace(bytes.fromhex(before), bytes.fromhex(after))
        assert altered != leaf
        elf(name, caller + altered, bad)

    # Windows passes the two arguments in RCX and RDX. Save RDI and RSI
    # and reserve shadow space below the caller's eight stack elements.
    win_entry = bytes.fromhex("57 56 55 48 89 e5 48 83 ec 60")
    # Release the allocation before popping RBP, RSI and RDI in the epilogue.
    win_store = store[:-2] + bytes.fromhex("48 83 c4 60 5d 5e 5f c3")
    win_call = b"\xe8" + len(win_store).to_bytes(4, "little") + win_store
    win_leaf = bytes.fromhex("55 48 89 e5 48 83 ec 30 66 0f 1f 44 00 00 48 89 4d f8 48 89 55 f0") + select_min
    for reg, callee, error in ((1, win_leaf, None), (2, win_leaf, None), (6, win_leaf, bad), (1, leaf, bad)):
        bound = bytes([0xb8 + reg, 7, 0, 0, 0])
        caller = win_entry + bound + win_call
        # The caller saves three registers and allocates 96 bytes. The callee saves
        # RBP and releases its 48 or 16 bytes with LEAVE just before the final RET.
        frames = (
            (0, len(caller), "0a b2 03 50 02 60 01 70"),
            (len(caller), len(caller + callee) - 1, "08 52 01 50" if callee == win_leaf else "08 12 01 50"),
        )
        image = pe64_text_image(caller + callee, frames)
        run_probe(probe, "x86_64-windows", image, work, f"umin_{reg}_{len(callee)}", error)

    # The unsigned decimal loop relays the quotient via RAX in debug builds.
    digits = bytes.fromhex(
        "41 57 41 54 48 83 ec 20 49 89 e4 49 bf cd cc cc cc cc cc cc cc "
        "48 89 74 24 10 31 ff 48 8b 44 24 10 48 89 c6 48 85 f6 76 1d "
        "41 88 04 3c 48 89 f0 49 f7 e7 48 c1 ea 03 48 89 d0 48 89 c6 "
        "48 83 c7 01 48 85 f6 77 e3 48 83 c4 20 41 5c 41 5f c3"
    )
    elf("relay", digits)
    elf("wrong_relay", digits.replace(bytes.fromhex("48 89 d0"), bytes.fromhex("48 89 c8")),
        "write overlaps return address")
    elf("lost_init", digits.replace(bytes.fromhex("48 8b 44"), bytes.fromhex("48 8b 7c")), bad)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not __debug__:
        parser.error("verification checks require Python assertions")
    runner = direct_runner("x86_64-linux", ROOT)
    if runner is None:
        raise RuntimeError("an x86_64-linux runner is required")
    qq = args.qq.resolve()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(*command):
        return subprocess.run(command, cwd=ROOT, env=env, capture_output=True, timeout=90)

    def checked(*command):
        result = run(*command)
        if result.returncode:
            raise RuntimeError(result.stderr.decode(errors="replace") or result.stdout.decode(errors="replace"))
        return result.stdout

    build = (qq, "build", "--release", "-t", "x86_64-linux")

    def verify(src, exe):
        receipt = exe.with_suffix(".json")
        checked(*build, "--verify-output", "--receipt", receipt, "-o", exe, src)
        verified_artifact(receipt.read_bytes(), exe, "x86_64-linux", True)

    with tempfile.TemporaryDirectory(prefix="qq_x64_verify_cmov_") as tmp:
        work = Path(tmp)
        counters, probe = work / "counters.qq", work / "counters"
        counters.write_text("""main() uses io:
 xs uint[5]=[0,2147483648,15,16,18]
 a=0;b=0
 for x in xs:
  if 2147483649>x>2147483647: a++
  elif 13<=x<20: b++
 print_u(a);print_u(b)
""", encoding="utf-8")
        verify(counters, probe)
        assert checked(*runner, probe) == b"1\n3\n"

        literal_src, literal_exe = work / "literal.qq", work / "literal"
        literal_src.write_text(LITERAL_PROGRAM, encoding="utf-8")
        verify(literal_src, literal_exe)
        assert checked(*runner, literal_exe) == b"31\n"

        src, ref, exe = (work / f for f in ("gzip.qq", "plain", "verified"))
        src.write_text(PROGRAM, encoding="utf-8")
        checked(*build, "-o", ref, src)
        verify(src, exe)
        assert exe.read_bytes() == ref.read_bytes(), "verification changed the executable"
        sample = "".join(random.Random(1729).choices(string.ascii_letters, k=16_384))
        for data in ("hello world", sample):
            stream = checked(*runner, exe, data)
            assert gzip.decompress(stream) == data.encode("ascii"), "gzip round trip failed"
            if data == sample:
                assert stream[3] == 0 and (stream[10] >> 1) & 3 == 2, "expected a dynamic Huffman block"

    # Keep the driver's module search path separate from the gzip.qq fixture.
    with tempfile.TemporaryDirectory(prefix="qq_x64_frames_") as tmp:
        work = Path(tmp)
        probe_src, probe = work / "frames.qq", work / "frames"
        probe_src.write_text(PROBE_QQ, encoding="utf-8")
        checked(qq, "build", "--release", "-t", "native", "-O2", "-o", probe,
                ROOT / "selfhost/src/receipt.qq", probe_src)
        check_debug_frames(probe, work)

    checked(qq, "test", "-t", "native", "selfhost/src/verify_mc_x64_cmov_test.qq")
    decoder = "selfhost/src/verify_x64_decode_test.qq"
    report = checked(qq, "test", "-t", "x86_64-linux", "--release", "--verify-output", "--no-cache", "--json", decoder)
    check_tests(report, [decoder], "x86_64-linux", verify_output=True)
    print("PASS x64 decoder, debug frame bounds, conditional moves and verified gzip output")


if __name__ == "__main__":
    main()
