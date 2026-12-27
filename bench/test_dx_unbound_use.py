#!/usr/bin/env python3
"""Check recovery when a resource declaration omits its binding."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
HINT = "resource binding needs a name. Write 'use name = expression'"
INVALID = (
    "work():\n @use open()\n",
    "work() { @use open(); _=^+1 }\n",
    "work():\n @use fs.open(\n  \"file\"\n )?\n",
    "work() { @use open() }\nbad(^+): return\n",
)
VALID = """mut drops uint=0
struct Guard: n uint
Guard.close() uses state: drops+=n
open(n uint) Guard: Guard{n}
use(n uint) uint: n
id(n uint) uint: n
scope() uses state:
 use g = open(2)
 if true { use h = open(3); assert(h.n==3) }
 assert(g.n==2)
plain():
 use fn(uint) uint = id
 assert(use(5)==5)
scoped():
 use Fn(uint) uint = |x| x+1
 assert(use(5)==6)
owned() uses alloc:
 use OwnedFn(uint) uint = move |x| { x+1 }
 assert(use(5)==6)
braced() uses state { use=7; use Guard{3}; assert(use==7) }
main() uses alloc state:
 assert(use(2)==2)
 plain()
 scoped()
 owned()
 braced()
 scope()
 assert(drops==8)
"""


def check(tool, root, setup):
    def run(*args, status=0):
        proc = subprocess.run([tool, *args, "app.qq"], cwd=root, env=setup,
                              capture_output=True, text=True, timeout=25)
        assert proc.returncode == status, (tool, args, proc.stdout, proc.stderr)
        return proc.stdout

    src = root / "app.qq"
    for case in INVALID:
        first = [(ln, text.index("@") + 1) for ln, text in enumerate(case.splitlines(), 1) if "@" in text]
        later = [(ln, text.replace("@", "").index("^") + 1)
                 for ln, text in enumerate(case.splitlines(), 1) if "^" in text]
        src.write_text(case.replace("@", "").replace("^", ""), encoding="utf-8")
        result = json.loads(run("check", "--fix", "--dry-run", "--json", status=1))
        errors = result["errors"]
        assert not result.get("edits"), (tool, case, result)
        assert [(e["line"], e["col"]) for e in errors] == first + later, (tool, case, errors)
        assert (errors[0]["code"], errors[0]["msg"]) == ("E010", HINT), (tool, case, errors)
        assert "fix" not in errors[0], errors

    src.write_text(VALID, encoding="utf-8")
    run("run", "-t", "interp")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    setup = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-unbound-use-") as work:
        for tool in (args.qqc, args.qq):
            check(str(tool.resolve()), Path(work), setup)
    print("PASS resource names, parser recovery and contextual use")


if __name__ == "__main__":
    main()
