"""Exercise kernel records and ELF attribution offline. Pass --qq for a live optimized child."""
import argparse
import errno
import hashlib
import json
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

from qq_profile import build, compare, linux, report, run, sampling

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


class Symbols(unittest.TestCase):
    counters = sys.platform == "linux" and HOST in linux.ARCH

    def setUp(self):
        if not QQ:
            self.skipTest("pass --qq for direct ELF integration")
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)

    def build(self, src, capture=None):
        exe = self.root / "app"
        cmd = [QQ, "build", "--profile", "--verify-output", "-t", "x86_64-linux", "-o", exe, src]
        subprocess.run(cmd, check=True, timeout=30)
        _, _, ranges = linux._elf(exe)
        if capture and self.counters:
            subprocess.check_output([QQ, "profile", "--allocations", "--save", self.root / capture, src], timeout=30)
        names = {name for i in range(len(ranges.starts)) for name in ranges.labels(i)}
        # Discard only the build-local ordinal, as the profile comparison does.
        return {n.rsplit("$", 1)[0] if "$" in n and n.rsplit("$", 1)[1].isdigit() else n for n in names}

    def compare(self, focus):
        cmd = [QQ, "profile", "--compare", self.root / "before", self.root / "after", "--focus", focus, "--json"]
        return json.loads(subprocess.check_output(cmd, timeout=30))["hotspots"]

    def test_runtime_frames(self):
        # A historical user symbol can lack source rows. Require a known boundary.
        for boundary in ("other", "__qq_init"):
            table = symbols(("__qq_rt_arg", 16, 8), (boundary, 24, 8), ("__qq_rt_args_len", 32, 8))
            with patch.object(linux, "_lines", return_value={}):
                frames = linux._paths(Path("p"), 0x1000, table, {(0x1010, 0x1020): 1})["frames"]
            self.assertNotIn("runtime", frames["__qq_rt_arg@0x10"])
            self.assertEqual("runtime" in frames["__qq_rt_args_len@0x20"], boundary == "__qq_init")

        src = self.root / "same.qq"
        src.write_text("""__qq_rt_arg(n uint) uint: n+1
main() uses io:
 print_u(__qq_rt_arg(args_len()))
 print_i(-1)
""")
        exe = self.root / "app"
        for target in ("x86_64-linux", "aarch64-linux"):
            subprocess.run([QQ, "build", "--profile", "--verify-output", "-t", target, "-o", exe, src],
                           check=True, timeout=30)
            _, base, table = linux._elf(exe)
            samples = {(addr,): 1 for addr in table.starts}
            frames = linux._paths(exe, base, table, samples)["frames"].values()
            helpers = {f["name"] for f in frames if f.get("runtime")}
            self.assertIn("__qq_rt$print_i", helpers)
            self.assertIn("__qq_rt$print_u", helpers)
            self.assertNotIn("__qq_rt_arg", helpers)
            user, = (f for f in frames if f["name"].startswith("__qq_rt_arg$"))
            self.assertEqual(user["line"], 1)

    def test_generic_symbol_identity(self):
        self.check_identity(self.root, "")

    def sync(self, project):
        paths = patch.dict(os.environ, QQ_HOME=str(self.root / "home"), QQ_CACHE=str(self.root / "cache"))
        paths.start()
        self.addCleanup(paths.stop)
        qq = shutil.which(QQ) or QQ
        subprocess.check_output([Path(qq).resolve(), "sync", "--json"], cwd=project, timeout=30)

    def test_dependency_symbol_identity(self):
        project = self.root / "project"
        project.mkdir()
        (project / "qq.toml").write_text('name="app"\n[deps]\nleft={path="../left"}\nright={path="../right"}\n')
        self.check_identity(project, "@")

    def check_identity(self, project, prefix):
        # Both builds call the same functions with an Item from a different model.qq.
        src = project / "value.qq"
        for side in ("left", "right"):
            folder = self.root / side
            folder.mkdir()
            (folder / "model.qq").write_text("struct Item: n uint\nid<T>(x T) T: x\n")
            if prefix:
                (folder / "qq.toml").write_text(f'name="{side}"\nversion="1.0.0"\n')
                (folder / "lib.qq").write_text("id(n uint) uint: n\n")
        if prefix:
            self.sync(project)
        nested = set()
        expected = []
        for side, capture, delta in (("left", "before", -1), ("right", "after", 1)):
            src.write_text(f"""import {side}/model as item
struct Box<T>: val T
Box<T>.get() T: val
size<T>(x T) uint uses alloc:
 trust {{ free(alloc(20)) }}
 x.n
size_box<T>(x T) uint uses alloc:
 trust {{ free(alloc(30)) }}
 x.val.n
main() uses io alloc:
 b=Box<item.Item>{{item.Item{{item.id(args_len())}}}}
 print_u(size(b.get())+size_box(b))
""")
            labels = self.build(src, capture)
            module = f"{prefix}{side}/model"
            for name in (f"size${module}.Item", f"Box${module}.Item.get", f"{module}.id$u64"):
                self.assertIn(name, labels)
            digest, = [s for s in labels if s.startswith("size_box$h")]
            nested.add(digest)
            expected.extend([(f"value.size<{module}.Item>", delta, 20 * delta),
                             (f"value.size_box<value.Box<{module}.Item>>", delta, 30 * delta)])
        self.assertEqual(len(nested), 2)
        if self.counters:
            rows = self.compare("size")
            actual = [(r["name"], r["calls"]["delta"], r["requested_bytes"]["delta"]) for r in rows]
            self.assertCountEqual(actual, expected)

    def test_dependency_alias_order(self):
        # The direct import and its re-export must both keep the same dependency root.
        pkg = self.root / "vendor"
        pkg.mkdir()
        (pkg / "qq.toml").write_text('name="lib"\nversion="1.0.0"\n')
        (pkg / "lib.qq").write_text("id(x uint) uint: x\n")
        (pkg / "model.qq").write_text('pub import "./inner": Item\nplain(x uint) uint: x\n')
        (pkg / "inner.qq").write_text("struct Item: n uint\n")
        (self.root / "qq.toml").write_text('name="app"\n[deps]\nlib={path="vendor"}\n')
        src = self.root / "app.qq"
        imports = ["import lib/model as a\n", 'import "./vendor/model" as b\n']
        self.sync(self.root)
        for capture in ("before", "after"):
            src.write_text("".join(imports) + """size<T>(x T) uint uses alloc:
 trust { free(alloc(20)) }
 x.n
main() uses io alloc: print_u(size(a.Item{b.plain(args_len())}))
""")
            names = self.build(src, capture)
            self.assertIn("@lib/model.plain", names)
            self.assertIn("size$@lib/inner.Item", names)
            imports.reverse()
        if self.counters:
            row, = self.compare("size")
            self.assertEqual(row["name"], "app.size<@lib/inner.Item>")
            self.assertEqual(row["requested_bytes"], dict(before=20, after=20, delta=0))

    def test_named_callback(self):
        # The same named target can move. A different target can take its old line.
        src = self.root / "app.qq"
        targets = []
        for name, prefix in (("inc", ""), ("inc", "skip(x uint) uint: x\n"), ("add", "")):
            src.write_text(prefix + f"""{name}(x uint) uint: x+1
apply(f Fn(uint) uint) uint: f(3)
main() uses io: print_u(apply({name}))
""")
            target, = [n for n in self.build(src) if n.startswith("__fnclos")]
            targets.append(target)
        self.assertEqual(targets[0], targets[1])
        self.assertNotEqual(targets[0], targets[2])

    def test_erased_allocations(self):
        # Adding a function renumbers both adapters at this one move expression.
        nested = self.root / "nested"
        nested.mkdir()
        (nested / "model.qq").write_text("""apply(f OwnedFn(uint) uint) uint uses alloc: f(3)
work<T>(n T) uint uses alloc: apply(move |x| { x+(n as uint) })
""")
        src = self.root / "app.qq"
        groups = []
        for capture, extra in (("before", ""), ("after", "skip(x uint) uint: x\n")):
            src.write_text("import nested/model as m\n" + extra + """main() uses io alloc:
 print_u(m.work(args_len())+m.work(args_len() as u32))
""")
            names = self.build(src, capture)
            helpers = {n for n in names if n.startswith(("nested/model.__", "__erased$h"))}
            self.assertEqual(sum(n.endswith(".__invoke$") for n in helpers), 1, names)
            self.assertEqual(sum(".__pack$" in n for n in helpers), 2, helpers)
            groups.append(helpers)
            if self.counters:
                records = json.loads((self.root / capture).read_bytes())["records"].values()
                self.assertFalse(any("<lambda@1:" in r["name"] for r in records))
                self.assertTrue(helpers.issubset(r["name"] for r in records), helpers)
        self.assertEqual(*groups)
        if self.counters:
            rows = self.compare("__pack")
            self.assertEqual(len(rows), 2)
            for row in rows:
                self.assertIn(row["name"], groups[0])
                self.assertEqual(row["calls"], dict(before=1, after=1, delta=0))
                self.assertEqual(row["requested_bytes"]["delta"], 0)

    def test_shared_bridges(self):
        # Only the import order changes. The first use of a signature owns neither bridge.
        (self.root / "target.qq").write_text("inc(n uint) uint!bad(uint): fail bad(n)\n")
        for side in ("left", "right"):
            (self.root / f"{side}.qq").write_text("""import target
apply(f OwnedFn(uint) uint) uint uses alloc: f(3)
recover(cb Fn(uint) uint!bad(uint),n uint) uint: cb(n) catch { bad(v): v }
work<T>(n T) uint uses alloc: apply(move |x| { x+(n as uint) })+recover(target.inc,n as uint)
""")
        src = self.root / "app.qq"
        groups, profiles = [], []
        for capture, a, b in (("before", "left", "right"), ("after", "right", "left")):
            src.write_text(f"""import {a}
import {b}
main() uses io alloc: print_u(left.work(4)+right.work(5))
""")
            names = self.build(src, capture)
            shared = {n for n in names if n.startswith(("__erased$h", "__read_callback$h"))}
            self.assertEqual(len(shared), 3, names)
            thunk, = [n for n in names if n.startswith("target.__callback$h")]
            groups.append((shared, thunk))
            if self.counters:
                profile = json.loads((self.root / capture).read_bytes())
                profiles.append(profile)
                records = {r["name"]: r for r in profile["records"].values()}
                for name in shared:
                    r = records[name]
                    self.assertEqual((r["file"], r["line"], r["column"]), (None, 0, 0))
                self.assertEqual((records[thunk]["file"], records[thunk]["line"]), ("target.qq", 1))
        self.assertEqual(*groups)
        if self.counters:
            for focus, count in (("__erased", 2), ("__read_callback", 1), ("target.__callback", 1)):
                rows = self.compare(focus)
                self.assertEqual(rows, compare.compare(*profiles, 5, focus)["hotspots"])
                self.assertEqual(len(rows), count)
                for row in rows:
                    self.assertIn(row["name"], shared | {thunk})
                    self.assertEqual(row["calls"], dict(before=2, after=2, delta=0))

    def test_bridge_keys(self):
        from test_profile_compare import direct, elf_capture, events_capture

        def check(pair, expected):
            for path, data in zip(("before", "after"), pair):
                (self.root / path).write_text(json.dumps(data))
            rows = self.compare("__")
            self.assertEqual(rows, compare.compare(*pair, 5, "__")["hotspots"])
            self.assertEqual([r["name"] for r in rows], [expected])

        unknown = "[unresolved or shared]"
        invoke = "__erased$h" + "a"*64 + ".__invoke$"
        reader = "__read_callback$h" + "b"*64
        for name in (invoke, reader, invoke+"$1", "left."+invoke, reader[:-1], reader[:-1]+"F"):
            expected = name if name in (invoke, reader) else unknown
            pair = [elf_capture(name, d) for d in "ab"]
            for data in pair:
                frame, = data["frames"].values()
                del frame["file"], frame["line"]
            check(pair, expected)
            check([direct(("qqf_1", name, 0, 0, 2, 0), digest=d) for d in "ab"], expected)
            if expected != unknown:
                for data in pair:
                    key, = data["frames"]
                    data["frames"][key]["alias_count"] = 2
                    data["shared_symbols"] = {key: [dict(symbol=name), dict(symbol="other")]}
                check(pair, unknown)
                for data in pair:
                    frame, = data["frames"].values()
                    del frame["alias_count"], frame["image_start"], frame["image_end"]
                    del data["shared_symbols"], data["leaf_sites"]
                check(pair, unknown)
        pair = [events_capture(False) for _ in range(2)]
        for data, d in zip(pair, "ab"):
            data["build"]["artifact_sha256"] = d*64
            data["records"]["qqf_2"]["name"] = invoke
        check(pair, unknown)

    def test_move_specializations(self):
        # Two sites on one line and two instantiations of one site, nested in Box<F>.
        # Adding an unrelated expression changes every local closure number.
        program = """bias() uint: 2
struct Box<F>: f F
apply<T>(x T,n uint) uint uses alloc:
 acc=n
 for i..n:
  trust { free(alloc(20)) }
  acc+=x.f(i)
 acc
box<F>(f F) uint uses alloc: apply(Box<F>{f},500)
via<T>(t T) uint uses alloc: box(move |x uint| { x+(t as uint) })
main() uses io alloc:
 t=args_len()+bias()
 print_u(box(move |x uint| { x+t })+box(move |x uint| { t+x }))
 print_u(via(t)+via(t as u32))
"""
        src = self.root / "move.qq"
        labels = []
        for suffix, value in (("before", "2"), ("after", "1+1")):
            src.write_text(program.replace("uint: 2", "uint: " + value))
            sites = {s for s in self.build(src, suffix) if s.startswith(("apply$", "box$"))}
            self.assertEqual(len(sites), 8, sites)
            labels.append(sites)
        self.assertEqual(*labels)
        if self.counters:
            rows = self.compare("apply")
            self.assertEqual(len(rows), 4)
            for row in rows:
                self.assertEqual(row["calls"], dict(before=1, after=1, delta=0))
                self.assertEqual(row["requested_bytes"]["delta"], 0)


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
