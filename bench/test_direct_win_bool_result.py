#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Win64 C boolean returns through an erased function pointer."""
import argparse
import os
from pathlib import Path
import struct
import subprocess
import tempfile
from unittest.mock import patch

import emu_smoke
from direct_host import verified_artifact

ROOT = Path(__file__).resolve().parents[1]
TARGET = "x86_64-windows"
SOURCE = """extern qq_bool_abi_predicate() *byte

main() int uses mem:
 p=qq_bool_abi_predicate() as fn(uint) bool
 (p(0) as int) | (((!p(1)) as int) << 1)
"""


def run_bool(binary):
    from unicorn import UC_HOOK_CODE
    from unicorn.x86_const import UC_X86_REG_RAX, UC_X86_REG_RCX

    data = binary.read_bytes()
    opt = struct.unpack_from("<I", data, 0x3C)[0] + 24
    base = struct.unpack_from("<Q", data, opt + 24)[0]
    directory = struct.unpack_from("<I", data, opt + 120)[0]
    imports = emu_smoke._pe_imports(binary)
    fixture = "qq_bool_abi.dll"
    if imports[fixture] != ["qq_bool_abi_predicate"]:
        raise ValueError(f"unexpected fixture imports {imports[fixture]!r}")
    descriptor = base + directory + 20 * list(imports).index(fixture)
    calls = []

    def observe_emulator(*args, **kwargs):
        uc = emulator(*args, **kwargs)
        start = uc.emu_start

        def bind_and_start(*args, **kwargs):
            # Bind the getter after the PE loader resolves its import table.
            getter, predicate = 0x5000_0000, 0x5000_0001
            uc.mem_map(getter, 0x1000)
            uc.mem_write(getter, b"\xc3\xc3")
            iat = int.from_bytes(uc.mem_read(descriptor + 16, 4), "little")
            uc.mem_write(base + iat, struct.pack("<Q", getter))

            def result(uc, address, _size, _user):
                if address == getter:
                    uc.reg_write(UC_X86_REG_RAX, predicate)
                    return
                arg = uc.reg_read(UC_X86_REG_RCX)
                calls.append(arg)
                # Win64 defines the low byte of this return value.
                uc.reg_write(UC_X86_REG_RAX, (1 << 63) | int(arg != 0))

            uc.hook_add(UC_HOOK_CODE, result, begin=getter, end=predicate)
            uc.emu_start = start
            return start(*args, **kwargs)

        uc.emu_start = bind_and_start
        return uc

    emulator = emu_smoke.Uc
    with patch.object(emu_smoke, "Uc", observe_emulator):
        result = emu_smoke.run_pe64(binary)
    if (result, calls) != ((0, b"", b""), [0, 1]):
        raise ValueError(f"{binary.name}: result {result!r}, predicate arguments {calls!r}")


def check(qq, work):
    src = work / "main.qq"
    src.write_text(SOURCE, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    for profile, flags in (("dev", ()), ("release", ("--release",))):
        image = work / f"{profile}.exe"
        receipt = image.with_suffix(".json")
        build = [qq, "build", "-t", TARGET, *flags, src, "-lkernel32", "-lqq_bool_abi"]
        subprocess.run([*build, "--verify-output", "--receipt", receipt, "-o", image],
                       cwd=work, env=settings, check=True, timeout=30)
        verified_artifact(receipt.read_bytes(), image, TARGET, profile == "release")
        run_bool(image)
        print(f"PASS {profile} Win64 indirect C boolean return")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not emu_smoke.HAS_UNICORN:
        parser.error("the Unicorn Python package is required to run the Win64 machine code")
    with tempfile.TemporaryDirectory(prefix="qq-win-bool-") as temp:
        check(args.qq.resolve(), Path(temp).resolve())
