"""Exercise kernel records and ELF attribution offline. Pass --qq for a live optimized child."""
import argparse
import errno
import hashlib
import os
import platform
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from qq_profile import build, linux, report, run, sampling

QQ = None
HOST = platform.machine()
LINUX = sys.platform == "linux" and HOST in linux.ARCH and hasattr(os, "pidfd_open")


def event(kind, data=b"", misc=0):
    return struct.pack("<IHH", kind, misc, len(data) + 8) + data


def sample(ip, *returns, pid=42, tid=42, stamp=11):
    chain = [linux.USER, ip, *returns]
    return event(9, struct.pack(f"<QIIQQ{len(chain)}Q", ip, pid, tid, stamp, len(chain), *chain), 2)


def symbols(*rows):
    data = bytearray(b"\0")
    table = bytearray()
    for name, addr, size in rows:
        table.extend(struct.pack("<IBBHQQ", len(data), 18, 0, 1, 0x1000 + addr, size))
        data.extend(name.encode() + b"\0")
    return linux._Symbols(data, table, 1, 0x1010, 0x100)


class Records(unittest.TestCase):
    def test_threads_deadline_returns_and_repeated_calls(self):
        c = linux._Collector([], (), 12)
        # Return to a boundary. The last instruction of the caller owns the call.
        one = sample(0x1044, 0x1030, 0x1030, 0x1020)
        c.read(one * 2 + sample(0x1048, 0x1030, 0x1030, 0x1020, tid=43), 42)
        c.read(sample(0x1011, stamp=13) + sample(0x1012, pid=44), 42)
        self.assertEqual(c.tids, {42, 43})
        ranges = symbols(("hot", 64, 16), ("main", 16, 16), ("walk", 32, 16))
        lines = {0x1010: ("a.qq", 1), 0x1020: ("a.qq", 2), 0x1040: ("a.qq", 5), 0x1044: ("a.qq", 6)}
        with patch.object(linux, "_lines", return_value=lines):
            r = linux._paths(Path("qq-profiled"), 0x1000, ranges, c.samples)
        self.assertEqual(r["stacks"], [[["main@0x10", "walk@0x20", "walk@0x20", "hot@0x40"], 3]])
        self.assertEqual(r["leaf_sites"], [[0, 68, 2], [0, 72, 1]])
        self.assertEqual(r["pc_lines"], [[68, "a.qq", 6]])
        self.assertEqual(r["frames"]["hot@0x40"]["line"], 5)

    def test_aliases_and_symbol_gaps_do_not_claim_source(self):
        ranges = symbols(("one", 16, 16), ("two", 16, 16), ("other", 64, 16))
        with patch.object(linux, "_lines", return_value={0x1010: ("one.qq", 11)}) as lines:
            result = linux._paths(Path("p"), 0x1000, ranges, {(0x1010,): 3, (0x1020,): 5})
        lines.assert_called_once_with(Path("p"), [])
        key, = result["shared_symbols"]
        self.assertEqual([s["name"] for s in result["shared_symbols"][key]], ["one", "two"])
        self.assertNotIn("file", result["frames"][key])
        self.assertIn([[report.UNMAPPED], 5], result["stacks"])
        self.assertEqual(sum(p[-1] for p in result["leaf_sites"]), 3)
        with self.assertRaises(ValueError):
            symbols(("one", 16, 16), ("two", 24, 16))

    def test_unresolved_native_frames_keep_stack_weight(self):
        ranges = symbols(("hot", 16, 16),)
        hot, hole = 0x1014, 0x1030
        with patch.object(linux, "_lines", return_value={0x1010: ("probe.qq", 1), hot: ("probe.qq", 2)}):
            mapped = linux._paths(Path("p"), 0x1000, ranges,
                                  {(hot, hole): 3, (hole, hot): 2, (hole, hole, hot): 1, (hot,): 4})
        data = dict(mapped, schema=report.SCHEMA, method="linux.perf", unit="cpu_samples",
                    samples=10, interval_ms=1, threads=1)
        summary = report.rank(data, 5, "hot")
        self.assertEqual(summary["unresolved_samples"], 6)
        self.assertEqual(summary["matched_samples"], 10)
        self.assertEqual(summary["source_leaf_samples"], 7)

    def test_ring_wrap_and_incomplete_events(self):
        size, offset = 131072, 4096
        data = bytearray(offset + size)
        raw = sample(0x1010, 0x1050)
        tail = (1 << 36) - 4
        head = tail + len(raw)
        struct.pack_into("<QQQQ", data, linux.HEAD, head, tail, offset, size)
        data[-4:] = raw[:4]
        data[offset:offset+len(raw)-4] = raw[4:]
        ops = linux._atomics("x86_64")
        self.assertEqual(linux._take(data, *ops), raw)
        self.assertEqual(linux._take(data, *ops), b"")
        struct.pack_into("<Q", data, linux.HEAD, head + size - 8)
        with self.assertRaisesRegex(ValueError, "dropped"):
            linux._take(data, *ops)
        c = linux._Collector([], (), 12)
        for bad in (event(2), event(5), event(13), raw[:-1], event(9, raw[8:-8]), raw[:7]):
            with self.subTest(raw=bad), self.assertRaises(ValueError):
                c.read(bad, 42)

    @unittest.skipUnless(LINUX, "Linux event descriptors")
    def test_permission_failure_releases_earlier_rings_before_launch(self):
        # The first CPU succeeds, the second refuses. No live permissions are needed.
        with tempfile.TemporaryFile() as f:
            n = max(128 * 1024, linux.mmap.PAGESIZE)
            f.truncate(linux.mmap.PAGESIZE + n)
            f.seek(linux.HEAD + 16)
            f.write(struct.pack("<QQ", linux.mmap.PAGESIZE, n))
            f.flush()
            fd = os.dup(f.fileno())
            with patch.object(linux.ctypes, "CDLL") as lib, \
                    patch.object(os, "sched_getaffinity", return_value={0, 1}), \
                    patch.object(linux.ctypes, "get_errno", return_value=errno.EPERM), \
                    patch.object(linux, "_elf", return_value=(linux.ARCH[HOST][0], 0, [])), \
                    patch.object(shutil, "which", return_value="addr2line"), patch.object(sampling, "run_child") as run:
                lib.return_value.syscall.side_effect = [fd, -1]
                with self.assertRaisesRegex(PermissionError, "before launch"):
                    linux.capture(Path("qq-profiled"), [], 1, 1)
                run.assert_not_called()
            with self.assertRaises(OSError):
                os.fstat(fd)

    @unittest.skipUnless(hasattr(os, "wait4"), "requires child resource accounting")
    def test_measurement_failure_lets_the_child_finish_once(self):
        def fail(pid):
            raise ValueError("lost samples")

        with tempfile.TemporaryDirectory() as root:
            marker = Path(root) / "finished"
            cmd = [sys.executable, "-c", 'import sys; open(sys.argv[1], "ab").write(b"x")', marker]
            with self.assertRaisesRegex(ValueError, "lost samples"):
                sampling.run_child(cmd, Path(root) / "out", collect=fail)
            self.assertEqual(marker.read_bytes(), b"x")


PROBE = """import std/fs
import std/par

hot(n uint) uint:
 x=1
 for i in 1..n:
  x=(x*390625+i)%2147483647
 x

recurse(n uint) uint:
 if n==0: return hot(30000000)
 recurse(n-1)+n

main() int uses io alloc sync panic:
 fs.append_all(arg(1),"x") !_: return 10
 worker=par.go(recurse,2) !_: return 11
 print_u(recurse(3)+worker.join())
 0
"""


class Direct(unittest.TestCase):
    @unittest.skipUnless(LINUX and shutil.which("addr2line"), "Linux with binutils")
    def test_direct_native_and_cross_lines(self):
        if not QQ:
            self.skipTest("pass --qq for direct ELF integration")
        with tempfile.TemporaryDirectory() as root:
            src = Path(root) / "probe.qq"
            src.write_text(PROBE)
            exe = src.with_name("qq-profiled")
            for arch in linux.ARCH.keys() - {HOST}:
                subprocess.run([QQ, "build", "--profile", "-t", arch + "-linux", "-o", exe, src], check=True)
                machine, _, ranges = linux._elf(exe)
                self.assertEqual(machine, linux.ARCH[arch][0])
                start, = [addr for i, addr in enumerate(ranges.starts) if "hot" in ranges.labels(i)]
                file, line = linux._lines(exe, [start])[start]
                self.assertEqual((Path(file).name, line), ("probe.qq", 4))
            marker = src.with_name("once")
            try:
                args = argparse.Namespace(qq=QQ, program=src, argv=[str(marker)], seconds=5, interval_ms=1)
                r = run.profile(args, src.parent)
            except PermissionError as err:
                if "perf_event_open failed before launch" in str(err):
                    self.assertFalse(marker.exists())
                    self.skipTest(str(err))
                raise
            self.assertEqual(marker.read_bytes(), b"x")
            self.assertEqual(r["run"]["stdout_sha256"], hashlib.sha256(b"1373700243\n").hexdigest())
            build.validate(r)
            summary = report.rank(r, 3, "recurse")
            self.assertTrue(any(row.get("line") == 7 for row in summary["sites"]))
            self.assertEqual(summary["inclusive"][0]["name"], "recurse")
            self.assertEqual(r["threads"], 2)
            self.assertEqual(r["samples"], sum(n for _, n in r["stacks"]))
            self.assertTrue(any(line == 7 for _, _, line in r["pc_lines"]))
            self.assertTrue(any([r["frames"][k]["name"] for k in path][-5:] == ["recurse"] * 4 + ["hot"]
                                for path, _ in r["stacks"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(add_help=False)
    parser.add_argument("--qq")
    args, rest = parser.parse_known_args()
    QQ = args.qq
    unittest.main(argv=[sys.argv[0], *rest])
