"""Stop and step in Clang-free program and selected-test launches on Linux."""

import argparse
import os
import platform
import tempfile
from pathlib import Path
from unittest.mock import patch

from test_dap import ROOT, session

SOURCE = """probe(n uint) uint:
 doubled=n*2
 result=doubled+5
 result

main() uses io:
 print_u(probe(args_len()+5))

test "also selected":
 assert(false)

test "selected":
 assert(probe(7)==19)
"""
ARCH = {"x86_64": 62, "aarch64": 183, "riscv64": 243}


def debug(opts, src, **selector):
    with session(opts, src.parent) as client:
        thread, top = client.stop_at(src.name, src, 3, direct=True, **selector)
        assert "probe" in top["name"], top
        # Inspect the actual launched executable, including the temporary test driver.
        binary = Path(client.event("process")["name"]).read_bytes()
        assert binary[:4] == b"\x7fELF" and int.from_bytes(binary[18:20], "little") == ARCH[platform.machine()]
        assert b".debug_loc\0" in binary and b".interp\0" not in binary
        n = 7 if selector else 6
        assert int(client.watch(top, "doubled + n")) == 3 * n
        client.request("next", threadId=thread)
        stop = client.event("stopped")
        assert stop["reason"] == "step", stop
        after = client.request("stackTrace", threadId=thread)["stackFrames"][0]
        assert after["line"] == 4 and int(client.watch(after, "result")) == 2 * n + 5, after
        client.finish(thread)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["gdb", "lldb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq direct ") as td:
        src = Path(td) / "main.qq"
        src.write_text(SOURCE, encoding="utf-8")
        clang = Path(td) / "clang"
        clang.write_text('#!/bin/sh\nexit 1\n', encoding="utf-8")
        clang.chmod(0o755)
        with patch.dict(os.environ, PATH=td + os.pathsep + os.environ["PATH"]):
            debug(opts, src)
            debug(opts, src, test="selected")
            debug(opts, src, testLine=12)
            with session(opts, src.parent) as client:
                seq = client.send("launch", program=src.name, direct="true")
                reply = client.wait("request_seq", seq)
                assert not reply["success"] and "direct" in reply["message"], reply
    print("PASS", opts.adapter, platform.machine(), "direct program, selected tests and stepping")


if __name__ == "__main__":
    main()
