#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check Linux RV64 openat arguments without providing a heap."""
import os

from direct_host import build_verified
from linux_syscall import MASK, emulate, run

CI_SUITE = "sh"
TARGET = "riscv64-linux"
PATH = "qABC" + "x" * 4090 + "z"
SOURCE = f"""main() int uses io:
 name="{PATH}y"
 if open_fd(name,0,0)!=-1: return 1
 if open_fd(name[1..4],6,0)!=-1: return 2
 for mode..6:
  if open_fd(name[1..4],mode,0o600)!=17: return 3
 if open_fd(name[..4095],1,0)!=-1: return 4
 if open_fd(name[..4],0,0)!=0: return 5
 0
"""


def check(qq, std, work):
    source = work / "open.qq"
    source.write_text(SOURCE, encoding="ascii")
    for profile, flags in (("dev", []), ("release", ["--release"])):
        image = work / profile
        settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")
        build_verified(qq, TARGET, source, image, *flags, env=settings)
        # Six mode checks, the longest legal path, then a successful descriptor zero.
        responses = [(b"ABC", 17)] * 6 + [(PATH.encode("ascii"), -13), (b"qABC", 0)]
        seen = []

        def syscall(uc, nr, fd, path, options, permissions, *_):
            if nr == 134 and fd == 13:  # Ignore SIGPIPE at startup.
                return 0
            if nr == 56:  # openat
                if len(seen) >= len(responses):
                    raise RuntimeError(f"{profile} unexpected openat")
                want, result = responses[len(seen)]
                if fd != (-100 & MASK) or uc.mem_read(path, len(want) + 1) != want + b"\0":
                    raise RuntimeError(f"{profile} wrong directory or path at call {len(seen)}")
                seen.append((options, permissions))
                return result
            if nr in (93, 94):
                seen.append(fd)
                uc.emu_stop()
                return 0
            raise RuntimeError(f"{profile} unexpected syscall {nr} while opening a file")

        emulate(image, TARGET, syscall)
        expected = [(0x80000 | mode, 0o600) for mode in (0, 0x241, 0x42, 0x441, 0xc1, 2)]
        expected.extend([(0x80241, 0o644), (0x80000, 0o644), 0])
        if seen != expected:
            raise RuntimeError(f"{profile} openat and exit sequence {seen!r}, expected {expected!r}")
        print("PASS", TARGET, profile, "bounded open paths and modes")


if __name__ == "__main__":
    run(check, __doc__)
