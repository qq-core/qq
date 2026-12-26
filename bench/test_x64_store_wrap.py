#!/usr/bin/env python3
"""Exercise checked dynamic stack-array stores near unsigned index wrap."""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SOURCE = r"""
main() int uses io:
 a byte[4]
 x uint = 0x44332211
 i = args_len() - 2
 a[i + 1] = x as byte
 a[i + 2] = (x >> 8) as byte
 a[i + 3] = (x >> 16) as byte
 a[i + 4] = (x >> 24) as byte
 if a[0] != 0x11 || a[1] != 0x22 || a[2] != 0x33 || a[3] != 0x44: return 71
 return 0
"""

def main() -> None:
    compiler = Path(os.environ.get("QQ_X64_STORE_WRAP_QQ", ROOT / "bin" / "qq"))
    with tempfile.TemporaryDirectory(prefix="qq_x64_store_wrap_") as td:
        src = Path(td) / "store_wrap.qq"
        out = Path(td) / "store_wrap"
        src.write_text(SOURCE, encoding="utf-8")
        env = dict(os.environ, QQ_STD=str(ROOT / "std"))
        subprocess.run([str(compiler), "build", "--release", "-t", "x86_64-linux",
                        "--verify-output", "-o", str(out), str(src)],
                       check=True, env=env, timeout=45)
        rc = subprocess.run([str(out), "x"], check=False, env=env, timeout=10).returncode
    assert rc != 0, rc
    print("x86_64 checked dynamic stack-array wrap trapped")

if __name__ == "__main__":
    main()
