"""Check HTTP worker startup and dispatch of queued connections."""

from contextlib import ExitStack, closing
import os
from pathlib import Path
import shutil
import signal
import subprocess
import sys
from tempfile import TemporaryDirectory
import unittest

if __package__:
    from . import check
    from .load import port_line
else:
    import check
    from load import port_line

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
STRACE = shutil.which("strace")
QQ = shutil.which(os.environ.get("QQ_BIN", str(ROOT / "bin/qq")))


@unittest.skipUnless(sys.platform == "linux" and STRACE and QQ, "needs Linux, strace and qq")
class WorkerStartupTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        directory = TemporaryDirectory()
        cls.addClassCleanup(directory.cleanup)
        cls.work = Path(directory.name).resolve()
        cls.exe = cls.work / "http"
        subprocess.run([QQ, "build", "--release", "-o", cls.exe, HERE / "http.qq"], cwd=ROOT,
                       env=dict(os.environ, QQ_STD=str(ROOT / "std")), timeout=60, check=True)

    def failed_start(self, args, *faults):
        trace = self.work / "trace"
        calls = ",".join(name for name, _ in faults)
        command = [STRACE, "-qq", "-f", "--kill-on-exit", "-o", trace, "-e", f"trace={calls}"]
        for name, failure in faults:
            command.extend(["-e", f"inject={name}:error={failure}"])
        failed = subprocess.run([*command, self.exe, *args], cwd=self.work, capture_output=True, timeout=10)
        self.assertEqual(failed.returncode, 1, failed.stderr)
        self.assertEqual(failed.stdout, b"")
        return trace.read_text()

    def test_extra_argument_rejected_before_bind(self):
        # An ignored argument would leave the server running. Fail bind if it gets that far.
        calls = self.failed_start(["1", "2"], ("bind", "EADDRINUSE"))
        self.assertNotIn("bind(", calls)

    def test_worker_without_a_wake_handle_cannot_announce_the_port(self):
        calls = self.failed_start(["2"], ("eventfd2", "EMFILE"))
        self.assertRegex(calls, r"eventfd2\(.*\) += -1 EMFILE .*\(INJECTED\)")

    def test_poller_failure_before_serving(self):
        for workers in ("1", "2"):
            with self.subTest(workers=workers):
                calls = self.failed_start([workers], ("?epoll_wait,epoll_pwait", "EIO"))
                self.assertRegex(calls, r"epoll_p?wait\(.*\) += -1 EIO .*\(INJECTED\)")

    def test_port_write_failure_stops_the_server_and_joins_workers(self):
        with open("/dev/full", "wb") as output:
            for workers in ("1", "4"):
                with self.subTest(workers=workers):
                    failed = subprocess.run([self.exe, workers], stdout=output, stderr=subprocess.PIPE, timeout=5)
                    self.assertEqual(failed.returncode, 1, failed.stderr)
                    self.assertIn(b"write", failed.stderr)

    def test_queued_clients_share_both_workers(self):
        with subprocess.Popen([self.exe, "2"], stdout=subprocess.PIPE) as server, ExitStack() as stack:
            stack.callback(server.kill)
            port = port_line(server.stdout)
            # Queue a whole burst before either worker can accept a connection.
            server.send_signal(signal.SIGSTOP)
            self.assertTrue(os.WIFSTOPPED(os.waitpid(server.pid, os.WUNTRACED)[1]))
            clients = [stack.enter_context(closing(check.connection(port))) for _ in range(16)]
            for client in clients:
                client.connect()
            server.send_signal(signal.SIGCONT)
            for i, client in enumerate(clients, 1):
                self.assertEqual(check.send(client, check.usage(i, i, i)), check.totals(i, i, i, i))
            # Each epoll set also watches one listener or wake descriptor.
            descriptors = Path(f"/proc/{server.pid}/fdinfo").iterdir()
            counts = [path.read_bytes().count(b"tfd:") for path in descriptors]
            self.assertEqual([n - 1 for n in counts if n], [8, 8])

    def test_late_thread_failure_joins_started_workers(self):
        # Join the first worker even if the shutdown wake also fails.
        calls = self.failed_start(["4"], ("clone,clone3", "EAGAIN:when=2+"), ("write", "EIO:when=1"))
        self.assertRegex(calls, r"clone3?(?:\(| resumed>).*\) += [1-9][0-9]*")
        self.assertRegex(calls, r"EAGAIN .*\(INJECTED\)")
        self.assertRegex(calls, r"write\(.*?, 8\) += -1 EIO .*\(INJECTED\)")


if __name__ == "__main__":
    unittest.main()
