"""Check the launcher's process and counter buffer lifetime on Linux."""
import ctypes
import os
from pathlib import Path
import select
import shutil
import signal
import subprocess
import sys
import tempfile
import unittest

CLANG = shutil.which("clang")
SOURCE = Path(__file__).with_name("sample.c")


def build(launcher, *extra):
    subprocess.run([CLANG, "-std=c17", "-O1", "-g", "-fsanitize=address,undefined",
                    SOURCE, *extra, "-o", launcher], check=True, timeout=30)


def run_sample(launcher, directory, *args):
    child_env = dict(os.environ, ASAN_OPTIONS="detect_leaks=1:exitcode=79", UBSAN_OPTIONS="halt_on_error=1")
    return subprocess.run([launcher, "warm", *args], cwd=directory, env=child_env, capture_output=True, timeout=10)


@unittest.skipUnless(sys.platform == "linux" and CLANG, "Requires Linux and Clang")
class LauncherTest(unittest.TestCase):
    def test_workload_stops_when_launcher_dies(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        root = Path(temp.name).resolve()
        launcher, corpus = root / "sample", root / "input"
        corpus.mkdir()
        (corpus / "fixture").write_bytes(b"sample\n")
        build(launcher)

        # Adopt the child so both the old and fixed launchers can be tested without an orphan.
        prctl = ctypes.CDLL(None, use_errno=True).prctl
        set_subreaper, get_subreaper = 36, 37
        saved = ctypes.c_int()
        self.assertEqual(prctl(get_subreaper, ctypes.byref(saved), 0, 0, 0), 0, ctypes.get_errno())
        self.assertEqual(prctl(set_subreaper, 1, 0, 0, 0), 0, ctypes.get_errno())
        self.addCleanup(prctl, set_subreaper, saved.value, 0, 0, 0)

        workload = ("import os, sys\n"
                    "print(os.getpid(), flush=True)\n"
                    "sys.stdin.buffer.read(1)\n"
                    "raise SystemExit(42)\n")
        args = [launcher, "warm", sys.executable, "-I", "-c", workload]
        pid_line = b""
        with subprocess.Popen(args, cwd=corpus, stdin=subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.PIPE) as process:
            try:
                ready, _, _ = select.select([process.stdout], [], [], 10)
                if ready:
                    pid_line = process.stdout.readline()
            finally:
                process.kill()
                process.wait(timeout=10)
                # Close the input only after the launcher dies. A surviving workload exits 42.
                tail, errors = process.communicate(timeout=10)
        self.assertTrue(pid_line or tail, errors)
        _, status = os.waitpid(int(pid_line or tail), 0)
        self.assertTrue(pid_line, "workload did not start before the launcher was stopped")
        self.assertEqual(os.waitstatus_to_exitcode(status), -signal.SIGKILL)

    def test_counter_buffer_is_released_on_failed_samples(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            launcher = root / "sample"
            build(launcher)
            corpus, empty = root / "input", root / "empty"
            corpus.mkdir()
            empty.mkdir()
            (corpus / "fixture").write_bytes(b"sample\n")
            valid = ["--siblings", "0", "--"]
            bad = ["--siblings", "0", "0", "--"]
            reply = [sys.executable, "-I", "-c", "print('ok', end='')"]
            fail = [sys.executable, "-I", "-c", "raise SystemExit(1)"]
            cases = ((corpus, bad + reply, 125), (empty, valid + reply, 125),
                     (corpus, valid + fail, 1), (corpus, valid + [root / "missing"], 1),
                     (corpus, valid + reply, 0))
            for directory, args, code in cases:
                with self.subTest(directory=directory.name, args=args):
                    result = run_sample(launcher, directory, *args)
                    self.assertEqual(result.returncode, code, result.stderr.decode(errors="replace"))
                    if code:
                        self.assertEqual((result.stdout, result.stderr), (b"", b""))
                    else:
                        self.assertEqual(result.stdout, b"ok")
                        fields = result.stderr.splitlines()[0].split()
                        self.assertEqual(len(fields), 7)
                        self.assertEqual(fields[-3:], [b"1", b"1", b"1"])

    def test_masked_residency_stops_before_search(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            launcher, stub, corpus = root / "sample", root / "stub.c", root / "input"
            corpus.mkdir()
            (corpus / "fixture").write_bytes(b"sample\n")
            # Model a reader without write access even when tests run as the file owner.
            stub.write_text("""#include <sys/types.h>
#include <unistd.h>
uid_t __wrap_geteuid(void) { return (uid_t)-1; }
int __wrap_faccessat(int fd, const char *path, int mode, int flags) { return -1; }
""", encoding="ascii")
            build(launcher, stub, "-Wl,--wrap=geteuid", "-Wl,--wrap=faccessat")
            result = run_sample(launcher, corpus, sys.executable, "-I", "-c", "print('unexpected')")
            self.assertEqual(result.returncode, 125, result.stderr.decode(errors="replace"))
            self.assertEqual(result.stdout, b"")
            self.assertIn(b"ownership or write access", result.stderr)

    def test_residency_buffer_is_released_when_mincore_fails(self):
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp).resolve()
            launcher, stub, corpus = root / "sample", root / "stub.c", root / "input"
            corpus.mkdir()
            (corpus / "fixture").write_bytes(b"sample\n")
            stub.write_text("""#include <stddef.h>
int __wrap_mincore(void *addr, size_t len, unsigned char *vec) {
    (void)addr;
    (void)len;
    (void)vec;
    return -1;
}
""", encoding="ascii")
            build(launcher, stub, "-Wl,--wrap=mincore")
            result = run_sample(launcher, corpus, sys.executable, "-I", "-c", "print('unexpected')")
            self.assertEqual(result.returncode, 125, result.stderr.decode(errors="replace"))
            self.assertEqual((result.stdout, result.stderr), (b"", b""))


if __name__ == "__main__":
    unittest.main()
