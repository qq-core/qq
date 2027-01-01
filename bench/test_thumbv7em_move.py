#!/usr/bin/env python3
"""Run verified Cortex-M4 copies and assignments with overlapping ranges."""

import argparse
from pathlib import Path
import shutil
import subprocess
import tempfile

from test_thumbv7em import MPS2
from test_thumbv7em_raw import MACHINE, report, require, run


FIXTURE = Path(__file__).parent / "fixtures" / "thumbv7em_move_overlap.qq"
# Keep this program free of explicit copy calls so the assignment alone needs the move helper.
ASSIGN = """import board

struct Row: data ELEMENT[WIDTH]

_check(dst,src uint) bool uses mem:
 data ELEMENT[SPACE]
 for i..data.len: data[i]=(i as ELEMENT)^0xa5
 trust: *((&data[dst]) as *Row)=*((&data[src]) as const *Row)
 for i..data.len:
  pos=if i>=dst&&i-dst<WIDTH: src+(i-dst) else: i
  if data[i]!=((pos as ELEMENT)^0xa5): return false
 true

main() word uses mem mmio:
 n=(load(0x20001000 as const *word) as uint)&63
 ok=_check(n,0)&&_check(0,n)&&_check(n,n)
 board.init()
 board.put(if ok: '+' else: '!')
 board.done()
 if ok: 0 else: 1
"""


def assignment(element, width):
    return ASSIGN.replace("ELEMENT", element).replace("WIDTH", str(width)).replace("SPACE", str(width + 63))


def check(work, qq, profile, source):
    work.mkdir()
    (work / "board.qq").write_text(MPS2)
    (work / "app.qq").write_text(source)
    image, receipt = work / "image.bin", work / "image.json"
    build = [qq, "build", f"--{profile}", "--freestanding", "-t", "thumbv7em-raw", "-o", image]
    verified = [*build, "--verify-output", "--receipt", receipt]
    run(work, *build, "app.qq")
    raw = image.read_bytes()
    limit = 512
    run(work, *verified, "--stack-limit", str(limit), "app.qq")
    require(image.read_bytes() == raw, "ordinary and verified images differ")
    peak = report(work, raw, profile == "release", limit=limit)["machine_stack_peak_bytes"]
    require(peak > 0, "expected a machine stack bound")
    command = [*MACHINE, "-display", "none", "-monitor", "none", "-serial", "stdio",
               "-no-reboot", "-kernel", image.name]
    for n in (0, 1, 7, 8, 9, 13, 17, 63):
        loader = f"loader,addr=0x20001000,data={n},data-len=4"
        result = subprocess.run([*command, "-device", loader], cwd=work, stdin=subprocess.DEVNULL,
                                capture_output=True, timeout=15)
        require((result.returncode, result.stdout, result.stderr) == (0, b"+", b""), (n, result))
    prior = receipt.read_bytes()
    run(work, *verified, "--stack-limit", str(peak - 1), "app.qq", status=1, diagnostic="error[E136]")
    require((image.read_bytes(), receipt.read_bytes()) == (raw, prior), "rejection changed the image or receipt")
    print(f"PASS Cortex-M4 {work.name} overlapping copies, verified output and stack rejection")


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
    with tempfile.TemporaryDirectory(prefix="qq-thumb-move-") as temp:
        root = Path(temp).resolve()
        for profile in ("debug", "release"):
            check(root / f"{profile}-copy", args.qq.resolve(), profile, FIXTURE.read_text())
            # Cover the last four-register copy, the first wider copy and the runtime move.
            for element, width in (("word", 4), ("word", 5), ("word", 6), ("byte", 129)):
                work = root / f"{profile}-{element}-{width}"
                check(work, args.qq.resolve(), profile, assignment(element, width))


if __name__ == "__main__":
    main()
