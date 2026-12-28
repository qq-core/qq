#!/usr/bin/env python3
"""A reachable thread entry has its own call chain under --stack-limit."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from direct_host import unique_fields


WORKERS = """leaf(n uint):
 buf byte[96]
 buf[0]=n as byte
worker(n uint): leaf(n)
relay(n uint) uses mem sync:
 _=thread_spawn(worker,n)
 _=thread_spawn(worker,n+1)
main() uses mem sync:
 buf byte[96]
 _=thread_spawn(relay,buf[0] as uint)
"""

RECURSIVE = """work(n uint): if n!=0: work(n-1)
launch() uses mem sync: _=thread_spawn(work,2)
"""

# The recursive spawn starts another stack. The direct recursion above reuses the current one.
SPAWN_CHAIN = """spawn(n uint) uses mem sync:
 if n!=0: _=thread_spawn(spawn,n-1)
main() uses mem sync: spawn(2)
"""

DYNAMIC = """work(n uint): _=n
launch(f fn(uint)) uses mem sync: _=thread_spawn(f,0)
main() uses mem sync: launch(work)
"""


WRAP = """struct Item: n uint
struct Wrap: item ?Item
"""

STRUCTURAL = WRAP + """leaf(n uint) uint:
 buf byte[128]
 buf[0]=n as byte
 buf[127]=(n+1) as byte
 (buf[0] as uint)+(buf[127] as uint)
Item.close(): n=leaf(n)
main():
 w=Wrap{item=Item{n=7}}
 _=w.item!=none
"""

RECURSIVE_CLOSE = WRAP + """Item.close(): bounce(n)
bounce(n uint):
 w=Wrap{item=Item{=n}}
 _=w.item!=none
"""

PACKED_CLOSE = """struct Item: n uint, buf byte[128]
Item.close(): buf[0]=n as byte
packed struct Wrap: prefix byte, item Item
main():
 w=Wrap{prefix=1 item=Item{n=7}}
 _=w.prefix
"""


def structural_cleanup_cases(selfhost):
    yield "structural_exact", STRUCTURAL, 288, None
    yield "structural_short", STRUCTURAL, 287, (
        9, "'main' is 288 bytes, exceeding --stack-limit 287", " -> Item.close -> leaf)",
    )
    yield "recursive_close", RECURSIVE_CLOSE + "main(): bounce(7)\n", 4096, (
        4, "recursion cycle 'bounce -> __drop$", " -> Item.close -> bounce'",
    )
    yield "unreachable_close", RECURSIVE_CLOSE + "main(): _=0\n", 16, None
    # Selfhost counts both the packed field load and the aligned copy for its close.
    bound = 736 if selfhost else 464
    yield "packed_exact", PACKED_CLOSE, bound, None
    yield "packed_short", PACKED_CLOSE, bound - 1, (
        4, f"'main' is {bound} bytes, exceeding --stack-limit {bound - 1}", " -> Item.close)",
    )


def check(compiler, case, limit, expected, *flags):
    result = subprocess.run(
        [compiler, "check", "--json", "--no-cache", *flags, "--stack-limit", str(limit), case],
        capture_output=True, text=True, timeout=30,
    )
    rejected = expected is not None
    if result.returncode != int(rejected) or result.stderr:
        raise RuntimeError(f"Unexpected stack check command result {result}")
    report = json.loads(result.stdout, object_pairs_hook=unique_fields)
    if not isinstance(report, dict) or report.get("ok") is not (not rejected):
        raise RuntimeError(f"Unexpected stack check status from {result.args!r} with {report!r}")
    errors = report.get("errors", [])
    if expected is None:
        if errors != []:
            raise RuntimeError(f"Unexpected stack check diagnostics from {result.args!r} with {errors!r}")
        return
    line, *messages = expected
    if isinstance(errors, list) and len(errors) == 1 and isinstance(errors[0], dict):
        error = errors[0]
        detail = error.get("msg")
        if (error.get("level") == "error" and error.get("code") == "E136"
                and type(error.get("line")) is int and error["line"] == line
                and isinstance(detail, str) and all(message in detail for message in messages)):
            return
    raise RuntimeError(f"Expected one matching E136 from {result.args!r} with {errors!r}")


def run(stage0, selfhost):
    over = "'worker' is 128 bytes, exceeding --stack-limit 127 (call chain: worker -> leaf)"
    cases = [
        ("nested", WORKERS, 127, (4, over)),
        ("separate", WORKERS, 128, None),
        ("cycle", RECURSIVE + "main() uses mem sync: launch()\n", 4096, (1, "recursion cycle 'work -> work'")),
        ("unused", RECURSIVE + "main(): _=0\n", 16, None),
        ("launch_chain", SPAWN_CHAIN, 32, None),
        ("indirect", DYNAMIC, 4096, (2, "indirect call in 'launch'")),
    ]
    with tempfile.TemporaryDirectory(prefix="qq-worker-stack-") as root:
        for compiler, is_selfhost in ((stage0, False), (selfhost, True)):
            all_cases = [*cases, *structural_cleanup_cases(is_selfhost)]
            for name, source, limit, expected in all_cases:
                case = Path(root, name + ".qq")
                case.write_text(source, encoding="utf-8")
                check(compiler, case, limit, expected)
                check(compiler, case, limit, expected, "--safety-cfg-cutover")
    print(f"stack roots and cleanup passed {len(all_cases)} cases in both checker modes and both compilers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True)
    parser.add_argument("--selfhost", required=True)
    args = parser.parse_args()
    run(args.stage0, args.selfhost)
