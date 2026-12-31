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

from test_dap import ROOT, frame, require, session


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
    require(result.returncode == 1, result)
    header, body = result.stdout.split(b"\r\n\r\n")
    require(header == f"Content-Length: {len(body)}".encode(), result)
    response = json.loads(body)
    require(not response["success"] and response["request_seq"] == 5, response)
    require(response["command"] == "initialize" and label in response["message"], response)


def stalled_debugger(*, stall=True):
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
        require(stream.readline() == b"\r\n", header)
        request = json.loads(stream.read(int(header.split(b":", 1)[1])))
        command = request["command"]
        reply = {"seq": 0, "type": "response", "command": command, "request_seq": request["seq"], "success": True}
        if command == "diagnostics":
            sys.stderr.buffer.write(b"x" * 524288)
            sys.stderr.buffer.flush()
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
            require(stream.readline() == b"\r\n", other)
            follow = json.loads(stream.read(int(other.split(b":", 1)[1])))
            require(follow["command"] == "follow", follow)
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
        if command == "diagnostics" and request.get("arguments", {}).get("exit"):
            # The protocol can end before the debugger finishes reporting.
            os.close(1)
            sys.stderr.buffer.write(b"y" * 65537)
            sys.stderr.buffer.flush()
            return
        if command == "disconnect":
            if stall:
                time.sleep(30)
            return


@contextlib.contextmanager
def blocking_editor(qq, tools, *, stderr=None):
    with subprocess.Popen(
        [qq, "dap", "--adapter", "lldb"],
        cwd=tools,
        stdin=subprocess.PIPE,
        stdout=subprocess.PIPE,
        stderr=stderr,
        bufsize=0,
        start_new_session=True,
        env=dict(os.environ, TMPDIR=str(tools)),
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
        require(select.select([process.stdout], [], [], 5)[0], "no response")
        data = frame({"type": "request", "seq": 2, "command": "big", "arguments": {"data": "x" * 262144}})
        os.set_blocking(process.stdin.fileno(), False)
        while data:
            require(select.select([], [process.stdin], [], 5)[1], "blocked editor write")
            data = data[os.write(process.stdin.fileno(), data) :]
        process.stdin.close()
        status = process.wait(timeout=6)
        require(status == 0, f"blocked session exited with status {status}")
    # A truncated response EOF must not look like a successful session.
    with blocking_editor(qq, tools) as process:
        process.stdin.write(frame({"type": "request", "seq": 1, "command": "short"}))
        status = process.wait(timeout=6)
        output = process.stdout.read()
        require(status == 1 and not output, (status, output))


def diagnostic_pressure(qq, tools):
    def check(process):
        request = {"type": "request", "seq": 1, "command": "diagnostics", "arguments": {"exit": True}}
        process.stdin.write(frame(request))
        require(select.select([process.stdout], [], [], 5)[0], "stderr blocked the debugger")
        require(process.wait(timeout=5) == 0, "diagnostic teardown failed")
        header, body = process.stdout.read().split(b"\r\n\r\n")
        require(header == f"Content-Length: {len(body)}".encode(), header)
        reply = json.loads(body)
        require(reply["success"] and reply["request_seq"] == 1 and reply["command"] == "diagnostics", reply)
    with tempfile.TemporaryFile() as log, blocking_editor(qq, tools, stderr=log) as process:
        check(process)
        log.seek(0)
        sent = log.read()
        require(sent == b"x" * 524288 + b"y" * 65537, f"writable stderr received {len(sent)} bytes")
    # An editor that never reads its diagnostic pipe must still receive the reply.
    with blocking_editor(qq, tools, stderr=subprocess.PIPE) as process:
        check(process)
        sent = process.stderr.read()
        require(sent and not sent.strip(b"xy"), "missing or mixed diagnostic output")
    require(not list(tools.glob("qq_dap_*")), "diagnostic session left temporary files")


def stop_probe(qq, tools):
    marker = tools / "probing"
    adapter = tools / "lldb-dap"
    adapter.write_text(
        f"#!{sys.executable} -B\nimport time\nfrom pathlib import Path\n"
        f"Path({str(marker)!r}).touch()\ntime.sleep(30)\n",
        encoding="utf-8",
    )
    adapter.chmod(0o755)
    with blocking_editor(qq, tools) as process:
        deadline = time.monotonic() + 5
        while not marker.exists() and process.poll() is None and time.monotonic() < deadline:
            time.sleep(0.01)
        require(marker.exists(), "probe never started")
        process.terminate()
        require(process.wait(timeout=3) == 0, "probe shutdown failed")
        try:
            os.killpg(process.pid, 0)
        except ProcessLookupError:
            pass
        else:
            os.killpg(process.pid, signal.SIGKILL)
            raise AssertionError("probe left a debugger running")
    require(not list(tools.glob("qq_dap_*")), "probe left temporary files")


def probe_limits(qq, tools):
    # The adapter must see EOF on stdin. A valid prefix must not make a
    # truncated help page or a timed-out process look usable.
    lldb = tools / "lldb-dap"
    marker = tools / "launched"
    for mode in ("oversize", "exit", "stderr"):
        lldb.write_text(
            f"#!{sys.executable} -B\nimport os, sys\n"
            f"if '--help' not in sys.argv: open({str(marker)!r}, 'w').close()\n"
            "if sys.stdin.buffer.read(1): raise SystemExit(9)\n"
            f"mode = {mode!r}\n"
            "os.write(2 if mode == 'stderr' else 1, b'--launch-target --comm-file')\n"
            "if mode == 'oversize': os.write(1, b'x' * 65536)\n"
            "raise SystemExit(int(mode == 'exit'))\n",
            encoding="utf-8",
        )
        lldb.chmod(0o755)
        unavailable(qq, tools, "lldb", "lldb-dap")
        require(not marker.exists(), f"accepted {mode} probe")


def adapter_aliases(opts, tools):
    root = tools / "versions"
    legacy = root / "llvm-18/bin/lldb-dap"
    current = root / "llvm-20/bin/lldb-dap"
    gdb = root / "gdb"
    record = root / "selected"
    for path in (legacy, current, gdb):
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(
            f"#!{sys.executable} -B\nimport sys\nfrom pathlib import Path\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
            "from test_dap_adapters import stalled_debugger\n"
            "if '--help' not in sys.argv and '--batch' not in sys.argv:\n"
            f"    Path({str(record)!r}).write_text(str(Path(sys.argv[0]).resolve()))\n"
            "stalled_debugger(stall=False)\n",
            encoding="utf-8",
        )
        path.chmod(0o755)

    def selected(expected, *extra, adapter="auto"):
        fake = copy.copy(opts)
        fake.adapter = adapter
        record.unlink(missing_ok=True)
        search = os.pathsep.join(map(str, (root, *extra)))
        with patch.dict(os.environ, PATH=search), session(fake, root):
            actual = Path(record.read_text())
            require(actual == expected.resolve(), (actual, expected))

    alias = root / "lldb-dap"
    alias.symlink_to("lldb-dap-18")
    version = root / "lldb-dap-18"
    version.symlink_to(legacy)
    selected(gdb)
    selected(legacy, adapter="lldb")
    selected(current, current.parent)
    gdb.unlink()
    version.unlink()
    alias.unlink()
    alias.symlink_to(legacy)
    selected(legacy)


def gdb_startup(opts, tools):
    sdk = tools / 'qq SDK ☃ "local"'
    sdk.mkdir()
    marker = sdk / "_sdk.qq"
    marker.write_bytes((ROOT / "std/_sdk.qq").read_bytes())
    formatters = tools / "qq formatters ☃"
    formatters.mkdir()
    for name in ("qq_gdb.py", "qq_debug.py"):
        (formatters / name).touch()
    record = tools / "gdb argv.json"
    for name in ("gdb", "lldb-dap"):
        path = tools / name
        path.write_text(
            f"#!{sys.executable} -B\nimport json, sys\nfrom pathlib import Path\n"
            f"Path({str(record)!r}).write_text(json.dumps(sys.argv[1:]))\n"
            f"sys.path.insert(0, {str(Path(__file__).resolve().parent)!r})\n"
            "from test_dap_adapters import stalled_debugger\nstalled_debugger()\n",
            encoding="utf-8",
        )
        path.chmod(0o755)
    fake = copy.copy(opts)
    fake.adapter = "gdb"
    with patch.dict(os.environ, PATH=str(tools), QQ_STD=sdk.name):
        with session(fake, tools, formatters=formatters):
            args = json.loads(record.read_text())
            printer = str((formatters / "qq_gdb.py").resolve())
            require("-ix" in args and args[args.index("-ix") + 1] == printer, args)
            sdk_path = json.dumps(str(sdk.resolve()), ensure_ascii=False)
            require("set substitute-path std " + sdk_path in args, args)
    marker.write_text('const _SDK_VERSION str = "0.0.0-fixture"\n', encoding="utf-8")
    record.unlink()
    with patch.dict(os.environ, QQ_STD=str(sdk)):
        for adapter in ("gdb", "lldb"):
            unavailable(opts.qq, tools, adapter, "SDK version '0.0.0-fixture'")
    require(not record.exists(), "debugger ran before SDK validation")


def check(opts, tools):
    # An unsupported debugger may read stdin or return success for --help.
    for name, code in (("lldb-dap", 0), ("gdb", 1)):
        path = tools / name
        path.write_text(f"#!/bin/sh\nread line\necho 'No adapter support'\nexit {code}\n", encoding="utf-8")
        path.chmod(0o755)
    with patch.dict(os.environ, OS="Windows_NT"):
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
    adapter_aliases(opts, tools)
    probe_limits(opts.qq, tools)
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
        data = client.response(first)["data"]
        require(data == "z" * 262144, "incorrect payload after concurrent transfers")
        client.response(second)
        frames = client.request("stackTrace", threadId=1)
        top, *rest = frames["stackFrames"]
        require(top == {"name": "report.Account.credit", "source": {"name": ".qq.report.17"}}, top)
        require(frames["totalFrames"] == 4, frames)
        require([row["name"] for row in rest] == [".qq.report.17.extra", ".qq..0", "other.qq.report.17"], rest)
        rows = client.request("variables")["variables"]
        raw = "qqev_3_Green Shade.Green"
        require([row["value"] for row in rows] == ["Shade.Green", raw, raw], rows)
    with patch.dict(os.environ, PATH=search):
        stalled_pipes(opts.qq, tools)
    with patch.dict(os.environ, PATH=search), session(opts, tools, eof=True) as client:
        client.request("launch", program=str(src), direct=opts.fixtures_only)
        client.request("incomplete")
    with patch.dict(os.environ, PATH=str(tools)):
        diagnostic_pressure(opts.qq, tools)
        stop_probe(opts.qq, tools)
    gdb_startup(opts, tools)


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
