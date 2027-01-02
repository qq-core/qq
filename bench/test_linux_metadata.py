#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Linux metadata calls, path slices and failure outputs without providing a heap."""
import os
import struct

from direct_host import build_verified
from linux_syscall import MASK, emulate, run

CI_SUITE = "sh"
PATH = "qABC" + "x" * 4090 + "z"
SOURCE = f"""main() int uses io:
 name="{PATH}y"
 path=name[1..4]
 st uint[3]
 if file_size(7)!=8589934595||file_size(8)!=-1||file_size(9)!=-1: return 10
 if file_stat(0,&st)!=0||st[0]!=41: return 1
 if file_stat(0x80000000,&st)!=-1||st[0]!=41: return 2
 if path_stat(path,&st)!=0||st[0]!=8589934595||st[1] as int!=-7||st[2]!=0x81ed: return 3
 if file_stat(19,&st)!=-1||st[0]!=8589934595||st[1] as int!=-7||st[2]!=0x81ed: return 9
 if path_stat(name[1..17],&st)!=-1: return 11
 if path_stat("123456789abcdef\\x00",&st)!=-1: return 12
 if path_stat("123456789abcdef0\\x00123456789abcdef",&st)!=-1: return 13
 if path_stat(name[..4095],&st)!=-1||path_stat(name,&st)!=-1: return 4
 if path_stat("A\\x00B",&st)!=-1||path_stat("",&st)!=-1: return 5
 if path_stat(path,&st)!=-1||st[0]!=8589934595||st[1] as int!=-7||st[2]!=0x81ed: return 6
 for i..4:
  if sys_path_kind(path)!=i as int: return 7
 if sys_path_kind("A\\x00B")!=-1||sys_path_kind("")!=-1||sys_path_kind(name)!=-1: return 8
 0
"""


def check_image(image, target):
    # The kernel follows the final link for stat and preserves it for path_kind.
    expected = [
        (None, 7, 0x81ff, 2**33 + 3), (None, 8, 0x41ff, 9), (None, 9, 0, 0),
        (None, 0, 0x8000, 41), (b"ABC", 0, 0x81ed, 2**33 + 3), (None, 19, 0, 0),
        (PATH[1:17].encode("ascii"), 0, 0, 0), (b"", 0, 0, 0), (b"", 0, 0, 0),
        (PATH.encode("ascii"), 0, 0, 0), (b"", 0, 0, 0), (b"", 0, 0, 0), (b"ABC", 0, 0x8000, -1),
    ]
    expected.extend((b"ABC", 0x100, mode, 0) for mode in (0x21ff, 0x81ff, 0x41ff, 0xa1ff))
    expected.extend([(b"", 0x100, 0, 0)] * 2)
    seen = []

    def syscall(uc, nr, fd, path, buf, flags, *_):
        if nr == 134 and fd == 13:
            return 0
        if nr in (93, 94):
            seen.append(("exit", fd))
            uc.emu_stop()
            return 0
        if nr not in (79, 80) or len(seen) >= len(expected):
            raise RuntimeError(f"{image.name} unexpected metadata syscall {nr}")
        name, want, mode, size = expected[len(seen)]
        x64 = target == "x86_64-linux"
        width = 144 if x64 else 128
        if name is None:
            if nr != 80 or fd != want:
                raise RuntimeError(f"{image.name} expected fstat on descriptor {want}")
            buf = path
        elif (nr != 79 or fd != (-100 & MASK) or flags != want
              or uc.mem_read(path, len(name) + 1) != name + b"\0"):
            raise RuntimeError(f"{image.name} wrong metadata query at call {len(seen)}")
        elif not (path + len(name) + 1 <= buf or buf + width <= path):
            raise RuntimeError(f"{image.name} path overlaps metadata")
        seen.append((name, want, mode, size))
        if not mode:
            return -2
        data = bytearray(width)
        struct.pack_into("<I", data, 24 if x64 else 16, mode)
        struct.pack_into("<q", data, 48, size)
        struct.pack_into("<q", data, 88, -7)
        uc.mem_write(buf, bytes(data))
        return 0

    emulate(image, target, syscall)
    if seen != expected + [("exit", 0)]:
        raise RuntimeError(f"{image.name} metadata sequence stopped after {len(seen)} calls at {seen[-1:]!r}")


def check(qq, std, work):
    source = work / "metadata.qq"
    source.write_text(SOURCE, encoding="ascii")
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
    for target in ("x86_64-linux", "aarch64-linux", "riscv64-linux"):
        for profile, flags in (("dev", []), ("release", ["--release"])):
            image = work / f"{target}-{profile}"
            build_verified(qq, target, source, image, *flags, env=settings)
            check_image(image, target)
            print("PASS", image.name, "path and descriptor metadata")


if __name__ == "__main__":
    run(check, __doc__)
