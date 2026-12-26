#!/usr/bin/env python3
"""Check recovery and cleanup for tuple destructuring after use."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]
MSG = "'use' binds one name. Remove 'use' to destructure multiple values."
PREAMBLE = "pair() (uint, uint): (1, 2)\nmain():\n"
BAD = {
    "pair": PREAMBLE + " use a, b = pair()\n _=a+b\n",
    "three": PREAMBLE + " use a,b,c = (1, pair().0, 3)\n",
    "shadow": PREAMBLE + " use a,b := pair()\n",
}
OWNERS = """mut count uint=0
mut sum uint=0
struct Owner: tag uint
Owner.close() uses state:
 count+=1
 sum+=self.tag
pair() (Owner, Owner): (Owner{1}, Owner{2})
scoped() uses state:
 a,b=pair()
 _=a.tag+b.tag
main() int uses state:
 scoped()
 if count!=2 || sum!=3: return 1
 0
"""
CONTEXTUAL = """main() int:
 use, other=(1, 2)
 if use+other!=3: return 1
 0
"""


def run(cli, args, file, env):
    return subprocess.run([cli, *args, file.name], cwd=file.parent, env=env,
                          capture_output=True, text=True, timeout=20)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    pair = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-use-unpack-") as tmp:
        for name, source in BAD.items():
            path = Path(tmp) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            row = {"level": "error", "code": "E010", "file": path.name, "line": 3, "col": 2, "msg": MSG}
            for cli in pair:
                result = run(cli, ["check", "--no-cache", "--json", "--fix", "--dry-run"], path, env)
                assert result.returncode == 1 and json.loads(result.stdout) == {"ok": False, "errors": [row]}, (
                    cli, name, result)
                compact = run(cli, ["check", "--no-cache", "--compact"], path, env)
                assert compact.returncode == 1 and compact.stdout == f"{path.name}:3:2 E010 {MSG}\n", (
                    cli, name, compact)
        for name, source in (("owning", OWNERS), ("contextual", CONTEXTUAL)):
            path = Path(tmp) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            for cli, flags in ((pair[0], []), (pair[1], ["--strict-borrows"])):
                result = run(cli, ["run", "-t", "interp", *flags], path, env)
                assert result.returncode == 0, (cli, name, result)
    print("PASS paired use destructuring diagnostics and cleanup controls")


if __name__ == "__main__":
    main()
