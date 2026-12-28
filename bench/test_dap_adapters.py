"""Exercise debugger discovery and cleanup when an executable cannot service the editor."""

import argparse
import contextlib
import copy
import json
import os
import select
import signal
import subprocess
import sys
import tempfile
import time
from pathlib import Path
from unittest.mock import patch

from test_dap import ROOT, frame, session


def unavailable(qq, tools, adapter, label):
    req = {"seq": 5, "type": "request", "command": "initialize"}
    result = subprocess.run(
        [qq, "dap", "--adapter", adapter],
        input=frame(req),
        env=dict(os.environ, PATH=str(tools)),
        timeout=10,
        capture_output=True,
        check=False,
    )
    assert result.returncode == 1, result
    header, body = result.stdout.split(b"\r\n\r\n")
    assert header == f"Content-Length: {len(body)}".encode()
    response = json.loads(body)
    assert not response["success"] and response["request_seq"] == 5
    assert response["command"] == "initialize" and label in response["message"]


def stalled_debugger():
    if "--help" in sys.argv:
        print("--launch-target --comm-file")
        return
    if "--batch" in sys.argv:
        # GDB 14 can emit asynchronous events while reporting its version.
        sys.stdout.buffer.write(frame({"seq": 1, "type": "event", "event": "output"}))
        os.write(3, b"14")
        return
    stream = sys.stdin.buffer
    partial = False
    while header := stream.readline():
        assert stream.readline() == b"\r\n"
        request = json.loads(stream.read(int(header.split(b":", 1)[1])))
        command = request["command"]
        reply = {"seq": 0, "type": "response", "command": command, "request_seq": request["seq"], "success": True}
        if command == "short":
            sys.stdout.buffer.write(b"Content-Length: 300\r\n\r\n{")
            return
        if command == "blocked":
            reply["body"] = {"data": "z" * 262144}
            sys.stdout.buffer.write(frame(reply))
            sys.stdout.buffer.flush()
            time.sleep(30)
        if command == "fragment":
            # The debugger must be able to receive a second request while
            # the first response is only partially available.
            packet = frame(reply)
            sys.stdout.buffer.write(packet[:26])
            sys.stdout.buffer.flush()
            other = stream.readline()
            assert stream.readline() == b"\r\n"
            follow = json.loads(stream.read(int(other.split(b":", 1)[1])))
            assert follow["command"] == "follow"
            sys.stdout.buffer.write(packet[26:])
            reply.update(request_seq=follow["seq"], command="follow")
        if command == "crossing":
            # Neither large transfer fits in a pipe. The editor writes its
            # second request as soon as it receives the start event.
            sys.stdout.buffer.write(frame({"seq": 1, "type": "event", "event": "start"}))
            reply["body"] = {"data": "z" * 262144}
        if command == "stackTrace":
            reply["body"] = {
                "stackFrames": [
                    {"name": ".qq.report.Account.credit.17", "source": {"name": ".qq.report.17"}},
                    {"name": ".qq.report.17.extra"},
                    {"name": ".qq..0"},
                    {"name": "other.qq.report.17"},
                ],
                "totalFrames": 4,
            }
        if command == "variables":
            reply["body"] = {
                "variables": [
                    {"type": "qqet_3_Shade", "value": "qqev_3_Green Shade.Green"},
                    {"type": "qqet_7_Shade", "value": "qqev_3_Green Shade.Green"},
                    {"type": "qqt_str", "value": "qqev_3_Green Shade.Green"},
                ]
            }
        if command == "incomplete":
            partial = True
        if partial and command == "disconnect":
            sys.stdout.buffer.write(b"Content-Length: 100\r\n\r\n{")
            sys.stdout.buffer.flush()
            time.sleep(30)
        sys.stdout.buffer.write(frame(reply))
        sys.stdout.buffer.flush()
        if command == "disconnect":
            time.sleep(30)


@contextlib.contextmanager
def blocking_editor(qq, tools):
    with subprocess.Popen(
        [qq, "dap", "--adapter", "lldb"],
        cwd=tools,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        bufsize=0,
        start_new_session=True,
    ) as process:
        try:
            yield process
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()


def stalled_pipes(qq, tools):
    # Unlike Client, this editor cannot consume a response until its next
    # request has been written. Neither peer will read during teardown.
    with blocking_editor(qq, tools) as process:
        process.stdin.write(frame({"type": "request", "seq": 1, "command": "blocked"}))
        assert select.select([process.stdout], [], [], 5)[0], "no response"
        data = frame({"type": "request", "seq": 2, "command": "big", "arguments": {"data": "x" * 262144}})
        os.set_blocking(process.stdin.fileno(), False)
        while data:
            assert select.select([], [process.stdin], [], 5)[1], "blocked editor write"
            data = data[os.write(process.stdin.fileno(), data) :]
        process.stdin.close()
        assert process.wait(timeout=6) == 0
    # A truncated response EOF must not look like a successful session.
    with blocking_editor(qq, tools) as process:
        process.stdin.write(frame({"type": "request", "seq": 1, "command": "short"}))
        assert process.wait(timeout=6) == 1 and not process.stdout.read()


def check(opts, tools):
    # An unsupported debugger may read stdin or return success for --help.
    for name, code in (("lldb-dap", 0), ("gdb", 1)):
        path = tools / name
        path.write_text(f"#!/bin/sh\nread line\necho 'No adapter support'\nexit {code}\n", encoding="utf-8")
        path.chmod(0o755)
    unavailable(opts.qq, tools, "auto", "lldb-dap")
    unavailable(opts.qq, tools, "lldb", "lldb-dap")
    unavailable(opts.qq, tools, "gdb", "GDB")
    # A real debugger later on PATH must receive the original initialize.
    search = str(tools)
    if not opts.fixtures_only:
        search += os.pathsep + os.environ["PATH"]
        with patch.dict(os.environ, PATH=search), session(opts, tools):
            pass
        if opts.adapter != "auto":
            return
    lldb = tools / "lldb-dap"
    lldb.write_text("#!/bin/sh\nexec /bin/sleep 30\n", encoding="utf-8")
    unavailable(opts.qq, tools, "lldb", "lldb-dap")
    # A debugger can reply to disconnect and hang in teardown. Check both
    # process exit and removal of the temporary executable in session().
    lldb.write_text(
        f"#!{sys.executable} -B\nimport sys\nsys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
        "from test_dap_adapters import stalled_debugger\nstalled_debugger()\n",
        encoding="utf-8",
    )
    fake = copy.copy(opts)
    fake.adapter = "gdb"
    (tools / "gdb").write_bytes(lldb.read_bytes())
    with patch.dict(os.environ, PATH=str(tools)), session(fake, tools):
        pass
    src = tools / "main.qq"
    src.write_text("main() uses io: print_u(1)\n", encoding="utf-8")
    with patch.dict(os.environ, PATH=search), session(opts, tools) as client:
        client.request("launch", program=str(src), direct=opts.fixtures_only)
        first = client.send("fragment")
        second = client.send("follow")
        client.response(first)
        client.response(second)
        first = client.send("crossing")
        client.event("start")
        second = client.send("big", data="y" * 262144)
        assert client.response(first)["data"] == "z" * 262144
        client.response(second)
        frames = client.request("stackTrace", threadId=1)
        top, *rest = frames["stackFrames"]
        assert top == {"name": "report.Account.credit", "source": {"name": ".qq.report.17"}}, top
        assert frames["totalFrames"] == 4
        assert [row["name"] for row in rest] == [".qq.report.17.extra", ".qq..0", "other.qq.report.17"]
        rows = client.request("variables")["variables"]
        raw = "qqev_3_Green Shade.Green"
        assert [row["value"] for row in rows] == ["Shade.Green", raw, raw], rows
    with patch.dict(os.environ, PATH=search):
        stalled_pipes(opts.qq, tools)
    with patch.dict(os.environ, PATH=search), session(opts, tools, eof=True) as client:
        client.request("launch", program=str(src), direct=opts.fixtures_only)
        client.request("incomplete")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--adapter", choices=["lldb", "gdb", "auto"], default="auto")
    group.add_argument("--fixtures-only", action="store_true", help="use test adapters and direct Linux builds")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq adapters ") as td:
        check(opts, Path(td))
    print("PASS", "fixtures" if opts.fixtures_only else opts.adapter, "debugger discovery, framing and cleanup")


if __name__ == "__main__":
    main()
