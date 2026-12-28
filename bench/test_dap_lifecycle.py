"""Drive startup and teardown orders that do not follow the VS Code happy path."""

import argparse
import tempfile
from pathlib import Path

from test_dap import ROOT, session

SOURCE = """square(n uint) uint: n*n

main() uses io:
 print_u(square(6))
"""


def configure_first(opts, source):
    # Some clients finish configuration synchronously after GDB's initialized
    # event. The launch request only exists once configurationDone has replied.
    with session(opts, source.parent) as client:
        client.event("initialized")
        client.request("setBreakpoints", source={"path": str(source)}, breakpoints=[{"line": 4}])
        done = client.send("configurationDone")
        client.response(done)
        client.request("launch", program=str(source))
        stop = client.event("stopped")
        assert stop["reason"] == "breakpoint", stop
        client.finish(stop["threadId"])
    # The disconnect response has now drained even a delayed replay.
    assert all(m.get("request_seq") not in (0, done) for m in client.pending)


def cancel_pending(opts, source):
    with session(opts, source.parent, eof=True) as client:
        launch = client.send("launch", program=str(source))
        client.event("initialized")
        end = client.send("disconnect", terminateDebuggee=True)
        reply = client.wait("request_seq", launch)
        assert not reply["success"] and reply["command"] == "launch", reply
        client.response(end)


def compile_error(opts, source):
    broken = source.with_name("broken.qq")
    broken.write_text("main(): missing()\n", encoding="utf-8")
    with session(opts, source.parent) as client:
        client.event("initialized")
        launch = client.send("launch", program=str(broken))
        done = client.send("configurationDone")
        error = client.wait("request_seq", launch)
        assert not error["success"] and "missing" in error["message"], error
        client.response(done)


def short_circuit(opts, source):
    # Clang used to describe each lowered temporary in its own scope.
    # That gave LLDB three breakpoint locations on this single assertion.
    source.write_text(
        """import std/vec

struct Pair: id,score uint

main() uses alloc:
 scores=vec.from<uint>([17,19,21])
 view=scores[1..]
 top=vec.new<Pair>()
 top.push(Pair{4,21})
 top.push(Pair{7,19})
 assert(view[1]==21&&top[0].id==4)
""",
        encoding="utf-8",
    )
    with session(opts, source.parent) as client:
        thread, top = client.stop_at(str(source), source, 11)
        assert client.watch(top, "view.len") == "2"
        client.finish(thread)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["gdb", "lldb"], required=True)
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq startup ") as td:
        source = Path(td) / "main.qq"
        source.write_text(SOURCE, encoding="utf-8")
        if opts.adapter == "gdb":
            configure_first(opts, source)
            cancel_pending(opts, source)
            compile_error(opts, source)
        # Editors can disappear while a program is stopped. The adapter
        # should release the debugger and the executable even on bare EOF.
        with session(opts, source.parent, eof=True) as client:
            _, top = client.stop_at(str(source), source, 1)
            assert top["name"] == "square", top
        short_circuit(opts, source)
    print("PASS", opts.adapter, "configuration, cancellation and cleanup")


if __name__ == "__main__":
    main()
