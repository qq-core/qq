#!/usr/bin/env python3
"""Exercise checked dynamic byte stores near unsigned index wrap."""
import os
import subprocess
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
STACK_SOURCE = r"""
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


def slice_source(width, order):
    stores = "\n".join(f" a[i + {lane + 2}] = (v >> {lane * 8}) as byte" for lane in order)
    return f"""put(a []byte,i,v uint):
{stores}
 return
main() uses io:
 a byte[{width + 2}]
 put(a[..],args_len()-4,0x8877665544332211)
 for j..{width + 2}: print_u(a[j] as uint)
"""


def build(compiler, src, source):
    src.write_text(source, encoding="utf-8")
    out = src.with_suffix("")
    subprocess.run([compiler, "build", "--release", "-t", "x86_64-linux",
                    "--verify-output", "-o", out, src], check=True, timeout=45)
    return out


def run(out, extra_args):
    return subprocess.run([out, *(["x"] * extra_args)], capture_output=True, text=True, timeout=10)


def check_slice(compiler, root, order):
    width = len(order)
    out = build(compiler, root / f"slice{width}.qq", slice_source(width, order))
    data = [17 * (lane + 1) for lane in range(width)]
    # Two wrapped starts and an ordinary start each store the full word.
    for start in range(3):
        expected = "".join(f"{b}\n" for b in ([0] * start + data + [0] * (2 - start)))
        result = run(out, start + 1)
        assert (result.returncode, result.stdout, result.stderr) == (0, expected, ""), (start, result)
    # Exercise wrap between lanes and indices beyond the slice length.
    for extra_args in (0, 4, 5):
        result = run(out, extra_args)
        assert (result.returncode, result.stdout) == (1, ""), result
        assert result.stderr.startswith("qq trap 0x05"), result


def main() -> None:
    compiler = Path(os.environ.get("QQ_X64_STORE_WRAP_QQ", ROOT / "bin" / "qq"))
    os.environ["QQ_STD"] = str(ROOT / "std")
    with tempfile.TemporaryDirectory(prefix="qq_x64_store_wrap_") as td:
        root = Path(td)
        out = build(compiler, root / "store_wrap.qq", STACK_SOURCE)
        rc = run(out, 1).returncode
        assert rc != 0, rc
        check_slice(compiler, root, (0, 1, 2, 3))
        check_slice(compiler, root, (6, 0, 3, 1, 7, 4, 2, 5))
    print("PASS x86_64 scalar and fused byte-store bounds across index wrap")


if __name__ == "__main__":
    main()
