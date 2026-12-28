"""Debug a handled error in one selected test, with and without package link inputs."""

import argparse
import tempfile
from pathlib import Path

from test_dap import ROOT, session

SOURCE = """read(n uint) uint!bad(uint):
 if n==0: fail bad(41)
 n

test "also selected": assert(false)

test "selected":
 value=read(0) catch bad(v): v
 assert(value==41)
"""
STOP = SOURCE.splitlines().index(" assert(value==41)") + 1


def selected(opts, src, direct):
    with session(opts, src.parent) as client:
        thread, frame = client.stop_at(src.name, src, STOP, direct=direct, test="selected")
        assert int(client.watch(frame, "value")) == 41
        client.finish(thread)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["gdb", "lldb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq test driver ") as td:
        src = Path(td) / "main.qq"
        src.write_text(SOURCE, encoding="utf-8")
        selected(opts, src, True)
        # A selected test must not silently drop a package's C search paths.
        (src.parent / "qq.toml").write_text(
            'name = "maths"\nversion = "0.1.0"\nentry = "main.qq"\n[link]\nsearch = ["."]\n',
            encoding="utf-8",
        )
        with session(opts, src.parent) as client:
            launch = client.send("launch", program=src.name, direct=True, test="selected")
            error = client.wait("request_seq", launch)
            assert not error["success"] and "omit direct" in error["message"], error
        selected(opts, src, False)
    print("PASS", opts.adapter, "selected test payloads and C link inputs")


if __name__ == "__main__":
    main()
