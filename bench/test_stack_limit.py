#!/usr/bin/env python3
"""A reachable thread entry has its own call chain under --stack-limit."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile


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


def check(compiler, case, limit, expected, *flags):
    result = subprocess.run(
        [compiler, "check", "--json", "--no-cache", *flags, "--stack-limit", str(limit), case],
        capture_output=True, text=True, timeout=30,
    )
    assert result.returncode == int(expected is not None), (compiler, case, result)
    report = json.loads(result.stdout)
    if expected is None:
        assert report["ok"], report
        return
    error, = report["errors"]
    line, message = expected
    assert (error["code"], error["line"]) == ("E136", line), error
    assert message in error["msg"], error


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
        for name, source, limit, expected in cases:
            case = Path(root, name + ".qq")
            case.write_text(source)
            for compiler in (stage0, selfhost):
                check(compiler, case, limit, expected)
                check(compiler, case, limit, expected, "--safety-cfg-cutover")
    print(f"worker stack roots passed {len(cases)} cases in both checker modes and both compilers")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True)
    parser.add_argument("--selfhost", required=True)
    args = parser.parse_args()
    run(args.stage0, args.selfhost)
