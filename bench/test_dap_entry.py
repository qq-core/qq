"""Stop at the first qq statement and preserve source breakpoints at and after it."""

import argparse
import platform
import sys
import tempfile
from pathlib import Path

from test_dap import ROOT, frame, session

PROGRAM = """square(n uint) uint:
 n*n

main() uses io:
 defer: puts("done")
 // Work starts here.
 x=args_len()
 print_u(square(x+1))
 assert(x>0)

test "other": assert(false)

test "first run":
 x=args_len()+1
 assert(square(x)==x*x)
 assert(args_len()==0)
"""
MAIN = PROGRAM.splitlines().index(" x=args_len()") + 1
TEST = PROGRAM.splitlines().index('test "first run":') + 1


def launch(opts, source, direct, selector, shared):
    line = TEST + 1 if selector else MAIN
    here = source.parent.parent
    with session(opts, here) as c:
        token = c.send(
            "launch", program=str(source), direct=direct, stopOnEntry=True, **selector
        )
        c.event("initialized")

        def set_points(*lines):
            points = [{"line": n} for n in lines]
            return c.request(
                "setBreakpoints", source={"path": str(source)}, breakpoints=points
            )["breakpoints"]

        set_points(line)
        set_points()
        user = set_points(line, line + 1) if shared else set_points(line + 1)
        c.request("configurationDone")
        c.response(token)
        for expected in (line, line + 1):
            stop = c.event("stopped")
            thread = stop["threadId"]
            top = c.request("stackTrace", threadId=thread)["stackFrames"][0]
            assert top["line"] == expected and Path(top["source"]["path"]).samefile(
                source
            ), top
            ids = stop.get("hitBreakpointIds", [])
            if expected == line and not shared:
                assert stop["reason"] == "entry" and not ids, stop
            else:
                point = user[0] if expected == line else user[-1]
                assert stop["reason"] == "breakpoint", stop
                if ids:
                    assert ids == [point["id"]], (point, stop)
            if expected == line:
                c.request("continue", threadId=thread)
            else:
                assert int(c.watch(top, "x")) >= 1
                c.finish(thread)
        for msg in c.pending:
            assert msg.get("request_seq") != 0, msg
            if msg.get("event") == "breakpoint":
                assert msg["body"]["breakpoint"]["id"] >= 0, msg


def configure_first(
    opts, source, direct, expected, *, target=None, function=None, **selector
):
    # Clients may wait for configurationDone before sending launch.
    with session(opts, source.parent) as c:
        c.request("configurationDone")
        c.request(
            "launch", program=str(source), direct=direct, stopOnEntry=True, **selector
        )
        stop = c.event("stopped")
        thread = stop["threadId"]
        top = c.request("stackTrace", threadId=thread)["stackFrames"][0]
        assert stop["reason"] == "entry" and top["line"] == expected, (stop, top)
        assert Path(top["source"]["path"]).samefile(target or source), top
        if function:
            assert top["name"] == function, top
        c.finish(thread)
        return top


def initializers(opts, source, direct):
    # A stop before main must leave the one-shot active. Trust has no separate
    # code and the first defer in its body runs after the print.
    source.write_text(
        """seed() uint:
 x=11
 x+1
mut n uint=seed()
main() uses io, state:
 trust:
  defer: puts("late")
  print_u(n)
 puts("done")
""",
        encoding="utf-8",
    )
    with session(opts, source.parent) as c:
        thread, _ = c.stop_at(str(source), source, 2, direct=direct, stopOnEntry=True)
        c.request("continue", threadId=thread)
        stop = c.event("stopped")
        top = c.request("stackTrace", threadId=stop["threadId"])["stackFrames"][0]
        assert stop["reason"] == "entry" and not stop.get("hitBreakpointIds"), stop
        assert top["line"] == 8, top
        c.finish(stop["threadId"])

    # The direct backends emit the add at -O0. Clang folds the discard
    # away, leaving the deferred call as the first instruction.
    source.write_text(
        'main() uses io:\n defer: puts("late")\n _=1+2\n', encoding="utf-8"
    )
    configure_first(opts, source, direct, 3 if direct else 2)

    # A breakpoint on the bare return can slide into the initializer below
    # main. It must stop at the deferred call, including across a trust block.
    source.write_text(
        """main() uses io, state:
 defer: print_u(n)
 trust:
  return

seed() uint:
 x=11
 x+1
mut n uint=seed()
""",
        encoding="utf-8",
    )
    configure_first(opts, source, direct, 2)


def folded(opts, source, direct):
    # A folded branch can leave only the deferred call in the line table.
    # A breakpoint on the condition can then slide into the next function.
    for branch in ("if true: return", "if !false: return", "while true:\n  return"):
        source.write_text(
            "main() uses io, state:\n defer: print_u(n)\n "
            + branch
            + "\n\nseed() uint: 7\nmut n uint=seed()\n"
        )
        # Clang keeps a branch on the loop header even at constant true.
        line = 3 if not direct and branch.startswith("while") else 2
        configure_first(opts, source, direct, line, function="main")

    # The initializer runs before main even though both share a line.
    for code, line in (
        ("seed() uint {7}; main() uses io, state {print_u(n)}", 1),
        ("seed() uint {\n 7}; main() uses io, state {print_u(n)}", 2),
        ("main() uses io, state {\n print_u(n)}; seed() uint {7}", 2),
    ):
        source.write_text(code + "\nmut n uint=seed()\n")
        configure_first(opts, source, direct, line, function="main")

    # The C11 symbol keeps the final 96 bytes of a long test name.
    label = "prefix " + "x" * 96 + ".tail"
    source.write_text(
        'test__seed() uint {7}; test "'
        + label
        + '" {assert(n==7)}\nmut n uint=test__seed()\n'
    )
    top = configure_first(opts, source, direct, 1, test=label)
    assert ".tail" in top["name"], top

    # Both C11 symbol prefixes are test__seed_. The function ID must still
    # distinguish the test from the earlier initializer. LLDB also treats
    # backticks as special inside a quoted function name.
    for label in ("seed", "a [b]+.`$ ☃"):
        source.write_text(
            'test__seed_(proof uint) uint {proof}; test "'
            + label
            + '" {assert(n==7)}\nmut n uint=test__seed_(7)\n'
        )
        with session(opts, source.parent) as c:
            c.request("configurationDone")
            c.request(
                "launch",
                program=str(source),
                direct=direct,
                test=label,
                stopOnEntry=True,
            )
            stop = c.event("stopped")
            thread = stop["threadId"]
            top = c.request("stackTrace", threadId=thread)["stackFrames"][0]
            assert stop["reason"] == "entry" and top["line"] == 1, (stop, top)
            assert top["name"].startswith("test"), top
            scopes = c.request("scopes", frameId=top["id"])["scopes"]
            for scope in scopes:
                if scope["name"].lower() in ("locals", "arguments"):
                    rows = c.request(
                        "variables", variablesReference=scope["variablesReference"]
                    )["variables"]
                    assert all(row["name"] != "proof" for row in rows), rows
            c.finish(thread)

    # The selected test sees user arguments, without driver arguments.
    prefix = 'test "same ☃" {assert(false)}; '
    source.write_text(
        prefix + 'test "same ☃" {assert(args_len()==2&&arg(0)=="a b"&&arg(1)=="☃")}\n'
    )
    configure_first(
        opts,
        source,
        direct,
        1,
        testLine=1,
        testColumn=len(prefix.encode()) + 1,
        args=["a b", "☃"],
    )

    # A receiver and an imported module can both define Worker.main.
    target = source.with_name("Worker.qq")
    target.write_text('main() uses io:\n puts("imported")\n')
    source.write_text(
        "import Worker as app\nstruct Worker: n uint\nWorker.main() uint: n\nmut n uint=Worker{7}.main()\n"
    )
    configure_first(opts, source, direct, 2, target=target)


def abandon(opts, source, direct, action):
    # Queue the final request before GDB can reply to entry setup.
    # Acknowledge each editor request exactly once, including configurationDone.
    with session(opts, source.parent, eof=True) as c:
        args = (
            {"requestId": c.seq + 1}
            if action == "cancel"
            else {"terminateDebuggee": True}
        )
        command = [
            ("launch", {"program": str(source), "direct": direct, "stopOnEntry": True}),
            ("configurationDone", {}),
            (action, args),
        ]
        expected = []
        batch = bytearray()
        for name, args in command:
            c.seq += 1
            expected.append((c.seq, name))
            batch.extend(
                frame(
                    {
                        "seq": c.seq,
                        "type": "request",
                        "command": name,
                        "arguments": args,
                    }
                )
            )
        c.process.stdin.write(batch)
        c.process.stdin.flush()
        c.process.wait(timeout=15)
    assert not c.reader.is_alive()
    messages = c.pending + list(c.incoming.queue)
    assert all(isinstance(msg, (dict, EOFError)) for msg in messages), messages
    replies = [
        m for m in messages if isinstance(m, dict) and m.get("type") == "response"
    ]
    assert sorted((m["request_seq"], m["command"]) for m in replies) == expected, (
        replies
    )
    result = {m["command"]: m for m in replies}
    assert result[action]["success"] and not result["launch"]["success"], replies
    if action == "cancel":
        assert result["launch"]["message"] == "cancelled", replies
        events = [m.get("event") for m in messages if isinstance(m, dict)]
        assert events.count("terminated") == 1 and "stopped" not in events, events


def retry(opts, source, direct):
    args = {"direct": direct, "stopOnEntry": True}
    with session(opts, source.parent) as c:
        if opts.adapter == "gdb":
            # Cancel before configuration. The old entry must never fire.
            first = c.send("launch", program=str(source), **args)
            c.event("initialized")
            c.request("cancel", requestId=first)
            failed = c.wait("request_seq", first)
            assert not failed["success"] and failed["message"] == "cancelled", failed
        else:
            # The file compiles, but LLDB reserves backticks for expressions.
            odd = source.with_name("odd`name.qq")
            odd.write_text(PROGRAM, encoding="utf-8")
            first = c.send("launch", program=str(odd), **args)
            failed = c.wait("request_seq", first)
            assert not failed["success"] and "entry breakpoint" in failed["message"], (
                failed
            )
        token = c.send("launch", program=str(source), test="first run", **args)
        c.request("configurationDone")
        c.response(token)
        stop = c.event("stopped")
        top = c.request("stackTrace", threadId=stop["threadId"])["stackFrames"][0]
        assert stop["reason"] == "entry" and top["line"] == TEST + 1, (stop, top)
        assert Path(top["source"]["path"]).samefile(source)
        c.finish(stop["threadId"])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--adapter", choices=["lldb", "gdb", "auto"], default="auto")
    parser.add_argument("--verbose", action="store_true")
    opts = parser.parse_args()
    opts.qq = opts.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq entry ") as td:
        source = Path(td) / "source dir" / "main.qq"
        source.parent.mkdir()
        source.write_text(PROGRAM, encoding="utf-8")
        loader = source.with_name("loader.qq")
        loader.write_text("import nested/program\n", encoding="utf-8")
        imported = source.parent / "nested" / "program.qq"
        imported.parent.mkdir()
        imported.write_text('main() uses io:\n puts("loaded")\n', encoding="utf-8")
        linux = sys.platform == "linux" and platform.machine() in (
            "x86_64",
            "aarch64",
            "riscv64",
        )
        for direct in (False, True) if linux else (False,):
            if opts.adapter == "gdb":
                for action in ("disconnect", "cancel"):
                    abandon(opts, source, direct, action)
            if opts.adapter == "gdb" or (opts.adapter == "lldb" and not direct):
                retry(opts, source, direct)
            configure_first(opts, source, direct, TEST + 1, testLine=TEST)
            configure_first(opts, loader, direct, 2, target=imported)
            for shared in (False, True):
                launch(opts, source, direct, {}, shared)
                test = {"testLine": TEST} if shared else {"test": "first run"}
                launch(opts, source, direct, test, shared)
            initializers(opts, source.with_name("init.qq"), direct)
            folded(opts, source.with_name("folded.qq"), direct)
    print(
        "PASS",
        opts.adapter,
        "program and test entry with shared, adjacent and cleared breakpoints",
    )


if __name__ == "__main__":
    main()
