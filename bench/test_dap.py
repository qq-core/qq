"""Drive a real DAP session through qq, including the native source and test launch paths."""

import argparse
import contextlib
import json
import os
import queue
import signal
import subprocess
import tempfile
import threading
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
PROGRAM = """inner(text str,n uint) uint uses io:
 doubled=n*2
 result=doubled+5
 puts(text)
 result

main() uses io:
 print_u(inner(arg(1),6))

test "reject selected":
 assert(false)

test "selected":
 assert(inner("test",6)==17)
"""
BREAK = 3


def frame(message):
    body = json.dumps(message, ensure_ascii=False).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


class Client:
    def __init__(self, process, verbose):
        self.process = process
        self.verbose = verbose
        self.seq = 0
        self.incoming = queue.Queue()
        self.pending = []
        self.reader = threading.Thread(target=self.read, daemon=True)
        self.reader.start()

    def read(self):
        try:
            while header := self.process.stdout.readline():
                assert header.startswith(b"Content-Length: "), header
                assert self.process.stdout.readline() == b"\r\n"
                body = self.process.stdout.read(int(header.split(b":", 1)[1]))
                self.incoming.put(json.loads(body))
            self.incoming.put(EOFError("adapter closed stdout"))
        except (AssertionError, OSError, ValueError) as error:
            self.incoming.put(error)

    def send(self, command, *, escaped=False, **arguments):
        self.seq += 1
        data = frame(
            {
                "seq": self.seq,
                "type": "request",
                "command": command,
                "arguments": arguments,
            }
        )
        if escaped:
            body = data.split(b"\r\n\r\n")[1].replace(b'"request"', rb'"reque\u0073t"')
            data = f"Content-Length: {len(body)}\r\n\r\n".encode() + body
        if self.verbose:
            print(">", command, arguments, flush=True)
        if self.seq == 1:
            self.process.stdin.write(data[:12])
            self.process.stdin.flush()
            data = data[12:]
        self.process.stdin.write(data)
        self.process.stdin.flush()
        return self.seq

    def wait(self, key, value):
        while True:
            for i, message in enumerate(self.pending):
                if (
                    key == "event"
                    and value == "exited"
                    and message.get("event") == "stopped"
                ):
                    stop = message["body"]
                    frames = self.request("stackTrace", threadId=stop["threadId"])
                    raise AssertionError(("unexpected second stop", frames))
                if message.get(key) == value:
                    return self.pending.pop(i)
            try:
                message = self.incoming.get(timeout=30)
            except queue.Empty as error:
                raise TimeoutError((key, value, self.pending[-4:])) from error
            if isinstance(message, Exception):
                raise message
            if self.verbose:
                print("<", str(message)[:650], flush=True)
            self.pending.append(message)

    def response(self, seq):
        reply = self.wait("request_seq", seq)
        assert reply["success"], reply
        return reply.get("body", {})

    def request(self, command, **arguments):
        return self.response(self.send(command, **arguments))

    def event(self, event):
        return self.wait("event", event).get("body", {})


@contextlib.contextmanager
def session(opts, folder, *, eof=False):
    cmd = [
        opts.qq,
        "dap",
        "--adapter",
        opts.adapter,
        "--formatters",
        ROOT / "editors/vscode",
    ]
    with (
        tempfile.TemporaryDirectory(prefix="qq dbg ") as temp,
        subprocess.Popen(
            cmd,
            cwd=folder,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            start_new_session=True,
            env=dict(os.environ, TMPDIR=temp),
        ) as process,
    ):
        client = Client(process, opts.verbose)
        try:
            client.request(
                "initialize",
                clientID="qq-test",
                adapterID="qq",
                pathFormat="path",
                linesStartAt1=True,
                columnsStartAt1=True,
                supportsVariableType=True,
            )
            yield client
            if eof:
                process.stdin.close()
            else:
                client.request("disconnect", terminateDebuggee=True)
            assert process.wait(timeout=10) == 0
            assert not list(Path(temp).glob("qq_dap_*")), (
                "adapter temporary directory left behind"
            )
        finally:
            if process.poll() is None:
                with contextlib.suppress(ProcessLookupError):
                    os.killpg(process.pid, signal.SIGKILL)
                process.wait()
            client.reader.join(timeout=3)


def debug(opts, src, *, configure_first=False, **selection):
    with session(opts, src.parent) as client:
        args = dict(program=src.name, cwd=".", args=["two words ☃"], **selection)
        if not configure_first:
            launch = client.send("launch", escaped=True, **args)
        client.event("initialized")
        breaks = client.request(
            "setBreakpoints", source={"path": str(src)}, breakpoints=[{"line": BREAK}]
        )
        assert len(breaks["breakpoints"]) == 1, breaks
        done = client.send("configurationDone")
        if configure_first:
            launch = client.send("launch", **args)
        client.response(done)
        client.response(launch)
        stop = client.event("stopped")
        assert stop["reason"] == "breakpoint", stop
        thread = stop["threadId"]
        frames = client.request("stackTrace", threadId=thread)["stackFrames"]
        assert len(frames) >= 2 and frames[0]["line"] == BREAK, frames
        assert Path(frames[0]["source"]["path"]).samefile(src), frames
        scopes = client.request("scopes", frameId=frames[0]["id"])["scopes"]
        variables = []
        for scope in scopes:
            if scope["name"].lower() in ("locals", "arguments"):
                variables.extend(
                    client.request(
                        "variables", variablesReference=scope["variablesReference"]
                    )["variables"]
                )
        assert any(item["value"] == "12" for item in variables), variables
        expected = "test" if selection else "two words ☃"
        assert any(expected in item["value"] for item in variables), variables
        client.request("next", threadId=thread)
        step = client.event("stopped")
        assert step["reason"] == "step", step
        after = client.request("stackTrace", threadId=thread)["stackFrames"][0]
        assert after["line"] > BREAK, after
        client.request("continue", threadId=thread)
        assert client.event("exited")["exitCode"] == 0
        client.event("terminated")


def startup(opts, src):
    # The return from the generated main used to be the next source line.
    src.write_text(
        'square(x uint) uint: x*x\n\nmain() uses io:\n puts("ready")\n print_u(square(3))\n',
        encoding="utf-8",
    )
    with session(opts, src.parent) as client:
        launch = client.send("launch", program=str(src))
        client.event("initialized")
        client.request(
            "setBreakpoints", source={"path": str(src)}, breakpoints=[{"line": 4}]
        )
        client.request("configurationDone")
        client.response(launch)
        thread = client.event("stopped")["threadId"]
        frames = client.request("stackTrace", threadId=thread)["stackFrames"]
        assert frames[0]["line"] == 4 and "main" in frames[0]["name"], frames
        assert Path(frames[0]["source"]["path"]).samefile(src), frames
        client.request("continue", threadId=thread)
        assert client.event("exited")["exitCode"] == 0
        client.event("terminated")


def invalid_launch(opts, src):
    with session(opts, src.parent, eof=True) as client:
        for arguments in (
            {"args": ["bad\u0000arg"]},
            {"args": [7]},
            {"cwd": "missing"},
            {"testLine": 0},
            {"test": "selected", "testLine": 13},
            {"test": "select"},
            {"stopOnEntry": "false"},
        ):
            seq = client.send("launch", program=src.name, **arguments)
            failure = client.wait("request_seq", seq)
            assert failure["command"] == "launch" and not failure["success"], failure


def example(opts):
    folder = ROOT / "examples/latency"
    source = folder / "report.qq"
    line = source.read_text(encoding="utf-8").splitlines().index(" r=Report{}") + 1
    for extra in (
        {"args": ["--demo", "/checkout"]},
        {"test": "nearest ranks and the slow tail"},
    ):
        with session(opts, folder) as client:
            seq = client.send("launch", program="main.qq", **extra)
            client.event("initialized")
            client.request(
                "setBreakpoints",
                source={"path": str(source)},
                breakpoints=[{"line": line}],
            )
            client.request("configurationDone")
            client.response(seq)
            stop = client.event("stopped")
            assert stop["reason"] == "breakpoint", stop
            thread = stop["threadId"]
            frame = client.request("stackTrace", threadId=thread)["stackFrames"][0]
            assert (
                Path(frame["source"]["path"]).samefile(source) and frame["line"] == line
            ), frame
            client.request(
                "setBreakpoints", source={"path": str(source)}, breakpoints=[]
            )
            client.request("continue", threadId=thread)
            assert client.event("exited")["exitCode"] == 0
            client.event("terminated")


def bad_launch(opts, src):
    with session(opts, src.parent) as client:
        launch = client.send("launch", program=str(src))
        failure = client.wait("request_seq", launch)
        assert not failure["success"] and src.name in failure["message"], failure


def no_adapter(qq, folder):
    # A dangling symlink or non-executable file must not win adapter discovery.
    with tempfile.TemporaryDirectory(dir=folder) as temp:
        tools = Path(temp)
        (tools / "lldb-dap").symlink_to("missing")
        (tools / "gdb").write_text("no executable", encoding="utf-8")
        request = {"seq": 5, "type": "request", "command": "initialize"}
        result = subprocess.run(
            [qq, "dap"],
            input=frame(request),
            env=dict(os.environ, PATH=temp),
            timeout=10,
            capture_output=True,
            check=False,
        )
        assert result.returncode == 1
        header, body = result.stdout.split(b"\r\n\r\n")
        assert header == f"Content-Length: {len(body)}".encode()
        response = json.loads(body)
        assert not response["success"] and response["request_seq"] == 5
        assert response["command"] == "initialize" and "lldb-dap" in response["message"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["lldb", "gdb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq debug ☃ ") as td:
        folder = Path(td)
        no_adapter(opts.qq, folder)
        src = folder / "-debuggee.qq"
        src.write_text(PROGRAM, encoding="utf-8")
        debug(opts, src)
        debug(opts, src, test="selected")
        debug(opts, src, testLine=13)
        if opts.adapter == "gdb":
            debug(opts, src, configure_first=True)
        invalid_launch(opts, src)
        startup(opts, src)
        src.write_text("main(): missing()\n", encoding="utf-8")
        bad_launch(opts, src)
        assert list(folder.iterdir()) == [src]
    example(opts)
    print(
        f"{opts.adapter} passed programs, tests, breakpoints, frames, locals, stepping, build errors and shutdown"
    )


if __name__ == "__main__":
    main()
