#!/usr/bin/env python3
"""Run verified Cortex-M4 bitfield operations with QEMU-provided inputs."""

import argparse
from pathlib import Path
import shutil
import struct
import subprocess
import tempfile

from test_thumbv7em import MPS2
from test_thumbv7em_raw import MACHINE, report, require, run

SOURCE = """import board

_emit(value word) uses mem mmio:
 for i..4: board.put((value>>(i*8)) as byte)

main() word uses mem mmio:
 x=load(0x20001000 as const *word)
 y=load(0x20001004 as const *word)
 board.init()
 _emit(x&4095)
 _emit((x&0xffff_f00f)|((y<<4)&0xff0))
 _emit(x>>12)
 board.done()
 0
"""


def boot(work, image, x, y):
    args = [*MACHINE, "-display", "none", "-monitor", "none", "-serial", "stdio", "-no-reboot",
            "-kernel", image.name, "-device", f"loader,addr=0x20001000,data={x:#x},data-len=4",
            "-device", f"loader,addr=0x20001004,data={y:#x},data-len=4"]
    result = subprocess.run(args, cwd=work, stdin=subprocess.DEVNULL, capture_output=True, timeout=15)
    expected = struct.pack("<III", x & 4095, (x & 0xfffff00f) | ((y << 4) & 0xff0), x >> 12)
    require((result.returncode, result.stdout, result.stderr) == (0, expected, b""), result)


def check(work, qq, profile):
    work.mkdir(parents=True)
    (work / "board.qq").write_text(MPS2)
    (work / "main.qq").write_text(SOURCE)
    image, receipt = work / "image.bin", work / "image.json"
    build = [qq, "build", f"--{profile}", "--freestanding", "-t", "thumbv7em-raw", "-o", image]
    verified = [*build, "--verify-output", "--receipt", receipt]
    run(work, *build, "main.qq")
    raw = image.read_bytes()
    limit = 512
    run(work, *verified, "--stack-limit", str(limit), "main.qq")
    require(image.read_bytes() == raw, "ordinary and verified images differ")
    report(work, raw, profile == "release", limit=limit)
    for x, y in ((0x12345678, 0xa5), (0xfedcab90, 0x5a)):
        boot(work, image, x, y)
    prior = receipt.read_bytes()
    run(work, *verified, "--stack-limit", "1", "main.qq", status=1, diagnostic="error[E136]")
    require((image.read_bytes(), receipt.read_bytes()) == (raw, prior), "rejection changed the image or receipt")
    print(f"PASS Cortex-M4 {profile} bitfields, verified output and stack rejection")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--require-emu", action="store_true")
    args = parser.parse_args()
    missing = [tool for tool in (MACHINE[0], "clang", "ld.lld") if not shutil.which(tool)]
    if missing:
        if args.require_emu:
            parser.error("missing " + ", ".join(missing))
        print("SKIP missing " + ", ".join(missing))
        return
    with tempfile.TemporaryDirectory(prefix="qq-thumb-bitfield-") as temp:
        for profile in ("debug", "release"):
            check(Path(temp).resolve() / profile, args.qq.resolve(), profile)


if __name__ == "__main__":
    main()
