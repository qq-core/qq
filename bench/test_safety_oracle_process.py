#!/usr/bin/env python3
"""Check the oracle subprocess input and process-group cleanup."""

import json
import os
from pathlib import Path
import socket
import subprocess
import sys
import tempfile
import unittest

from safety_oracle import _run_cmd

HERE = Path(__file__).resolve().parent
READ_INPUT = "import sys\nsys.stdout.write(sys.stdin.read())"
CHECK_INPUT = """
import json
import os
import sys
from safety_oracle import _run_cmd

command = [sys.executable, "-c", sys.argv[1]]
print(json.dumps(_run_cmd(command, os.environ.copy(), 5, ".")))
"""
WAIT_FOR_RELEASE = """
import os
import socket
import sys

if os.fork() == 0:
    with socket.socket(socket.AF_UNIX) as peer:
        peer.connect(sys.argv[1])
        peer.sendall(b"x")
        peer.recv(1)
    os._exit(0)
print("started", flush=True)
print("waiting", file=sys.stderr, flush=True)
os.wait()
"""


class OracleProcessTests(unittest.TestCase):
    def test_default_stdin_is_closed(self):
        result = subprocess.run(
            [sys.executable, "-B", "-c", CHECK_INPUT, READ_INPUT],
            cwd=HERE,
            input="ambient input",
            text=True,
            capture_output=True,
            timeout=15,
        )
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertEqual(json.loads(result.stdout), [0, "", "", False])

    def test_explicit_input_arrives(self):
        command = [sys.executable, "-c", READ_INPUT]
        result = _run_cmd(command, os.environ.copy(), 5, str(HERE), stdin_data="explicit input")
        self.assertEqual(result, (0, "explicit input", "", False))

    @unittest.skipUnless(os.name == "posix", "requires POSIX process groups")
    def test_timeout_stops_descendant_and_keeps_diagnostics(self):
        # Keep the peer private and the socket path short even with a long TMPDIR.
        with tempfile.TemporaryDirectory(dir="/tmp") as folder, socket.socket(socket.AF_UNIX) as listener:
            address = str(Path(folder) / "peer")
            listener.bind(address)
            listener.listen(1)
            listener.settimeout(3)
            command = [sys.executable, "-c", WAIT_FOR_RELEASE, address]
            result = _run_cmd(command, os.environ.copy(), 2, str(HERE))
            peer, _ = listener.accept()
            with peer:
                peer.settimeout(2)
                self.assertEqual(peer.recv(1), b"x")
                self.assertEqual(result, (None, "started\n", "waiting\n", True))
                self.assertEqual(peer.recv(1), b"")


if __name__ == "__main__":
    unittest.main()
