"""Drive a real DAP session through qq, including the native source and test launch paths."""

import argparse
import contextlib
import json
import os
import platform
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
# Match the limits in lsp_wire, which also reads DAP traffic.
MAX_HEADER = 64 * 1024
MAX_BODY = 16 * 1024 * 1024


def frame(message):
    body = json.dumps(message, ensure_ascii=False).encode()
    return f"Content-Length: {len(body)}\r\n\r\n".encode() + body


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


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
            stdout = self.process.stdout
            prefix = b"Content-Length: "
            while header := stdout.readline(MAX_HEADER + 1):
                if len(header) > MAX_HEADER:
                    raise ValueError(f"DAP header exceeds {MAX_HEADER} bytes")
                if not header.startswith(prefix) or not header.endswith(b"\r\n"):
                    raise ValueError(f"invalid DAP header {header!r}")
                digits = header[len(prefix):-2]
                if not digits.isdigit():
                    raise ValueError(f"invalid DAP message length {digits!r}")
                length = int(digits)
                if not 0 < length <= MAX_BODY:
                    raise ValueError(f"invalid DAP message length {length}")
                if stdout.readline(3) != b"\r\n":
                    raise ValueError("missing DAP header separator")
                body = stdout.read(length)
                if len(body) != length:
                    raise ValueError(f"truncated DAP body ({len(body)} of {length} bytes)")
                self.incoming.put(json.loads(body))
            self.incoming.put(EOFError("adapter closed stdout"))
        except (MemoryError, OSError, OverflowError, ValueError) as error:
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
                if key == "event" and message.get("success") is False:
                    raise AssertionError(message)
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
        if reply.get("success") is not True:
            raise AssertionError(reply)
        return reply.get("body", {})

    def request(self, command, **arguments):
        return self.response(self.send(command, **arguments))

    def event(self, event):
        return self.wait("event", event).get("body", {})

    def stop_at(self, program, source, line, **extra):
        seq = self.send("launch", program=program, **extra)
        self.event("initialized")
        self.request(
            "setBreakpoints", source={"path": str(source)}, breakpoints=[{"line": line}]
        )
        self.request("configurationDone")
        self.response(seq)
        return self.stopped_at("breakpoint", source, line)

    def stopped_at(self, reason, source, line):
        stop = self.event("stopped")
        require(stop["reason"] == reason, stop)
        thread = stop["threadId"]
        top = self.request("stackTrace", threadId=thread)["stackFrames"][0]
        path = top.get("source", {}).get("path")
        require(path and Path(path).samefile(source) and top["line"] == line, (source, line, top))
        return thread, top

    def step_to(self, thread, source, line):
        self.request("next", threadId=thread)
        stopped, _ = self.stopped_at("step", source, line)
        require(stopped == thread, (thread, stopped))

    def watch(self, frame, expression):
        return self.request(
            "evaluate", expression=expression, frameId=frame["id"], context="watch"
        )["result"]

    def finish(self, thread):
        self.request("continue", threadId=thread)
        exit_code = self.event("exited")["exitCode"]
        require(exit_code == 0, f"debuggee exited with status {exit_code}")
        self.event("terminated")


@contextlib.contextmanager
def session(opts, folder, *, eof=False, formatters=ROOT / "editors/vscode"):
    cmd = [
        opts.qq,
        "dap",
        "--adapter",
        opts.adapter,
        "--formatters",
        formatters,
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
            status = process.wait(timeout=10)
            if status != 0:
                raise AssertionError(f"debug adapter exited with status {status}")
            if list(Path(temp).glob("qq_dap_*")):
                raise AssertionError("adapter temporary directory left behind")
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
        require(len(breaks["breakpoints"]) == 1, breaks)
        done = client.send("configurationDone")
        if configure_first:
            launch = client.send("launch", **args)
        client.response(done)
        client.response(launch)
        stop = client.event("stopped")
        require(stop["reason"] == "breakpoint", stop)
        thread = stop["threadId"]
        frames = client.request("stackTrace", threadId=thread)["stackFrames"]
        require(len(frames) >= 2 and frames[0]["line"] == BREAK, frames)
        require(Path(frames[0]["source"]["path"]).samefile(src), frames)
        scopes = client.request("scopes", frameId=frames[0]["id"])["scopes"]
        variables = []
        for scope in scopes:
            if scope["name"].lower() in ("locals", "arguments"):
                variables.extend(
                    client.request(
                        "variables", variablesReference=scope["variablesReference"]
                    )["variables"]
                )
        values = {item["name"]: item["value"] for item in variables}
        require(values.get("doubled") == "12" and values.get("n") == "6", values)
        expected = "test" if selection else "two words ☃"
        require(expected in values.get("text", ""), values)
        value = client.watch(frames[0], "doubled + n")
        require(value == "18", ("doubled + n", value))
        client.step_to(thread, src, BREAK + 1)
        client.finish(thread)


def startup(opts, src):
    # The return from the generated main used to be the next source line.
    src.write_text(
        'square(x uint) uint: x*x\n\nmain() uses io:\n puts("ready")\n print_u(square(3))\n',
        encoding="utf-8",
    )
    with session(opts, src.parent) as client:
        thread, top = client.stop_at(str(src), src, 4)
        require("main" in top["name"], top)
        client.step_to(thread, src, 5)
        client.request("next", threadId=thread)
        client.event("stopped")
        end = client.request("stackTrace", threadId=thread)["stackFrames"][0]
        path = end.get("source", {}).get("path", "")
        require(path != str(src) or end["line"] == 5, end)
        client.finish(thread)


def runtime_output_stepping(opts, src):
    # Each print goes through a different runtime helper. Both steps must
    # return to the calling source, including the step onto the return value.
    src.write_text("main() int uses io:\n print_u(42)\n print_i(-43)\n 0\n", encoding="utf-8")
    with session(opts, src.parent) as client:
        thread, _ = client.stop_at(str(src), src, 2, direct=True)
        client.step_to(thread, src, 3)
        client.step_to(thread, src, 4)
        client.finish(thread)


def collisions(opts, src):
    # Both branch bindings must keep independent storage. The other names
    # interact with the C keyword, macro and generated identifier namespaces.
    src.write_text(
        """struct Account: balance uint
Account.credit(amount,register uint, UINT64_MAX uint, qqv_0,qqd_3_qqv_0 uint) uint uses io:
 total=balance+amount+register+UINT64_MAX+qqv_0+qqd_3_qqv_0
 if amount>0:
  change=11
  total+=change
 else:
  change=12
  total+=change
 index=total+2
 print_u(index)
 index

main() uses io:
 account=Account{5}
 assert(account.credit(1,2,3,4,5)==33)
 assert(account.credit(0,2,3,4,5)==33)
""",
        encoding="utf-8",
    )
    with session(opts, src.parent) as client:
        thread, top = client.stop_at(str(src), src, 11)
        amount = client.watch(top, "index + amount")
        require(amount == "34", ("index + amount", amount))
        balance = client.watch(top, "self->qqm_balance")
        require(balance == "5", ("self->qqm_balance", balance))
        client.request("setBreakpoints", source={"path": str(src)}, breakpoints=[])
        client.finish(thread)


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
            require(failure["command"] == "launch" and not failure["success"], failure)


def example(opts):
    folder = ROOT / "examples/latency"
    source = folder / "report.qq"
    line = source.read_text(encoding="utf-8").splitlines().index(" r=Report{}") + 1
    for extra in (
        {"args": ["--demo", "/checkout"]},
        {"test": "nearest ranks and the slow tail"},
    ):
        with session(opts, folder) as client:
            thread, frame = client.stop_at("main.qq", source, line, **extra)
            expected = "25" if "test" in extra else "4096"
            value = client.watch(frame, "recent.len")
            require(value == expected, ("recent.len", value))
            client.request(
                "setBreakpoints", source={"path": str(source)}, breakpoints=[]
            )
            client.finish(thread)


def bad_launch(opts, src):
    with session(opts, src.parent) as client:
        launch = client.send("launch", program=str(src))
        failure = client.wait("request_seq", launch)
        require(not failure["success"] and src.name in failure["message"], failure)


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
        require(result.returncode == 1, result)
        header, body = result.stdout.split(b"\r\n\r\n")
        require(header == f"Content-Length: {len(body)}".encode(), header)
        response = json.loads(body)
        require(not response["success"] and response["request_seq"] == 5, response)
        require(response["command"] == "initialize" and "lldb-dap" in response["message"], response)


def linked_sources(opts):
    with tempfile.TemporaryDirectory(prefix="qq source identities ") as td:
        folder = Path(td).resolve()
        physical = folder / "sources"
        physical.mkdir()
        logical = folder / 'linked "sources" ☃'
        logical.symlink_to(physical, target_is_directory=True)
        actual = physical / "main.qq"
        alias = logical / actual.name
        actual.write_text(
            "visit(n uint) uses io:\n print_u(n)\n\nmain() uses io:\n visit(1)\n visit(2)\n",
            encoding="utf-8",
        )
        for program, source, cleared in (
            (actual.name, alias, actual),
            (str(alias), actual, alias),
        ):
            with session(opts, logical) as client:
                thread, top = client.stop_at(program, source, 2, cwd=".")
                require(client.watch(top, "n") == "1", top)
                reply = client.request("setBreakpoints", source={"path": str(cleared)}, breakpoints=[])
                require(reply["breakpoints"] == [], reply)
                client.finish(thread)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["lldb", "gdb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    if opts.adapter == "lldb":
        linked_sources(opts)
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
        if platform.system() == "Linux" and platform.machine() == "x86_64":
            runtime_output_stepping(opts, src)
        collisions(opts, src)
        src.write_text("main(): missing()\n", encoding="utf-8")
        bad_launch(opts, src)
        files = list(folder.iterdir())
        require(files == [src], files)
    example(opts)
    print(
        f"{opts.adapter} passed programs, tests, breakpoints, frames, locals, stepping, build errors and shutdown"
    )


if __name__ == "__main__":
    main()
