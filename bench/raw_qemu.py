"""Run a table of expected results against one verified image per raw target and profile."""

import argparse
import json
import os
from pathlib import Path
import shutil
import struct
import subprocess
from tempfile import TemporaryDirectory

from direct_host import unique_fields
from test_a64_raw_boot import INPUT as A64_INPUT, TRAP_SHIM, machine as a64_machine
from test_bounded_alloc_rv32 import boot as boot_rv32
from test_rv32_raw_entry import INPUT as RV_INPUT
from test_thumbv7em import MPS2, ROOT, VIRT, run
from test_thumbv7em_raw import MACHINE as THUMB_MACHINE
from verify_receipts import check_receipt_schema

TARGETS = {
    "riscv32-raw": (RV_INPUT, ("qemu-system-riscv32", "-M", "virt", "-bios", "none"), VIRT),
    "thumbv7em-raw": (0x20040000, THUMB_MACHINE, MPS2),
    "aarch64-raw": (A64_INPUT, a64_machine("qemu-system-aarch64"), None),
}
SERIAL = ("-display", "none", "-monitor", "none", "-serial", "stdio")
LINK_TOOLS = ("clang", "ld.lld")
STACK_LIMIT = 4096


def suite_args(description):
    parser = argparse.ArgumentParser(description=description)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--target", choices=TARGETS)
    parser.add_argument("--require-qemu", action="store_true")
    return parser.parse_args()


def driver(address, uart, module, type_arg):
    if not uart:
        return f"import {module} as fixture\n\nmain() uint uses mem: fixture.run{type_arg}({address:#x})\n"
    return f"""import {module} as fixture
import board

main() word uses mem mmio:
 result=fixture.run{type_arg}({address:#x})
 board.init()
 for _..4:
  board.put(result as byte)
  result=result>>8
 board.done()
 0
"""


def check_verified_receipt(image, receipt, target, profile):
    report = json.loads(receipt.read_text(), object_pairs_hook=unique_fields)
    check_receipt_schema(report, image, target, True, stack_limit=STACK_LIMIT)
    if report["release"] is not (profile == "release") or any(
            report[key] for key in ("reachable_extern_count", "verified_syscalls", "verified_indirect_calls")):
        raise AssertionError(report)
    if target == "thumbv7em-raw" and (report["verified_functions"] <= 1 or
                                    2 * report["verified_instructions"] >= report["artifact_bytes"]):
        raise AssertionError(f"unexpected Thumb code coverage: {report}")


def run_tables(work, qq, target, profile, tables, tools, emulate, fixture, type_arg):
    addr, machine, board = TARGETS[target]
    work.mkdir()
    shutil.copyfile(Path(__file__).parent / "fixtures" / fixture, work / fixture)
    (work / "main.qq").write_text(driver(addr, board is not None, Path(fixture).stem, type_arg))
    if board is not None:
        (work / "board.qq").write_text(board)
    flags = (qq, "build", "--freestanding", f"--{profile}", "--stack-limit", str(STACK_LIMIT), "-t", target)
    image, receipt = work / "raw.bin", work / "image.json"
    run(work, *flags, "--verify-output", "--receipt", receipt.name, "main.qq", "-o", image.name)
    raw = image.read_bytes()
    check_verified_receipt(image, receipt, target, profile)
    run(work, *flags, "main.qq", "-o", "plain.bin")
    if raw != (work / "plain.bin").read_bytes():
        raise AssertionError(f"--verify-output changed the {target} {profile} image")
    if not emulate:
        return
    if board is None:
        (work / "entry.S").write_text(TRAP_SHIM.format(image="raw.bin"))
        run(work, tools["clang"], "--target=aarch64-none-elf", "-nostdlib", f"--ld-path={tools['ld.lld']}",
            "-Wl,--oformat=binary,-Ttext=0x40080000,-e,_start", "entry.S", "-o", "image.bin")
        if not (work / "image.bin").read_bytes().endswith(raw):
            raise AssertionError("AArch64 boot shim changed the verified payload")
        image = "image.bin"
    else:
        machine = (*machine, *SERIAL)
        image = "raw.bin"
    executable = tools[machine[0]]
    loader = f"loader,file=rows.bin,addr={addr:#x},force-raw=on"
    qemu = (executable, *machine[1:], "-no-reboot", "-kernel", image, "-device", loader)
    for label, data, expected in tables:
        (work / "rows.bin").write_bytes(data)
        if target == "riscv32-raw":
            (output, status), stderr = boot_rv32(executable, work / image, loader=loader)
        else:
            result = subprocess.run(qemu, cwd=work, capture_output=True, stdin=subprocess.DEVNULL, timeout=10)
            status, output, stderr = result.returncode, result.stdout, result.stderr
        answer = struct.pack("<I", expected) if board is not None else struct.pack("<cQ", b"R", expected)
        if (status, output, stderr) != (0, answer, b""):
            raise AssertionError(f"{target} {profile} {label} expected {answer!r}, "
                                 f"QEMU returned {(output, status)!r} {stderr!r}")


def run_suite(args, name, tables, fixture, type_args=None):
    os.environ["QQ_STD"] = str(Path(os.environ.get("QQ_STD") or ROOT / "std").resolve())
    targets = (args.target,) if args.target else TARGETS
    required = {target: (TARGETS[target][1][0], *(() if target == "riscv32-raw" else LINK_TOOLS)) for target in targets}
    names = {tool for row in required.values() for tool in row}
    tools = {name: Path(path).absolute() for name in names if (path := shutil.which(name))}
    missing = names - tools.keys()
    if missing and args.require_qemu:
        raise SystemExit("Missing " + ", ".join(sorted(missing)))
    qq = args.qq.resolve()
    print(f"Checking {tables[0][0]} per target and profile")
    with TemporaryDirectory(prefix=f"qq-{name}-") as temp:
        for target, commands in required.items():
            unavailable = missing.intersection(commands)
            if unavailable:
                print(f"SKIP {target} QEMU, missing {', '.join(sorted(unavailable))}")
            if target == "thumbv7em-raw" and missing.intersection(LINK_TOOLS):
                continue
            type_arg = type_args[target] if type_args else ""
            for profile in ("debug", "release"):
                run_tables(Path(temp) / f"{target}-{profile}", qq, target, profile,
                           tables, tools, not unavailable, fixture, type_arg)
                label = "QEMU" if not unavailable else "verified build"
                print(f"PASS {label} {target} {profile} {name}")
