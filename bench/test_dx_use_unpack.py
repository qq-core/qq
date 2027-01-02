#!/usr/bin/env python3
"""Check recovery and cleanup for tuple destructuring in conditions and after use."""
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


LET_NAME = """let(a,b uint) bool: a==b
main() uint:
 item ?uint=42
 if let(1,2): return 1
 if let=item: return let-42
 2
"""


def run(cli, args, file, env):
    return subprocess.run([cli, *args, file.name], cwd=file.parent, env=env,
                          capture_output=True, text=True, timeout=20)


def condition_bindings(tools, root, env):
    path = root / "condition.qq"
    for keyword, lhs in (("while", "a, b :="), ("if", "(a, b) ="), ("elif", "(a, b) :=")):
        head = "main() uint:\n item ?(uint,uint) = (17,25)\n"
        if keyword == "elif":
            head += " if false: return 0\n"
        pair = (f"condition bindings accept one name. Use `{keyword} pair = value: a, b = pair` "
                "for an optional pair or `a, b = value` for a plain pair")
        single = f"write `{keyword} name = value: ...` to bind an optional"
        for binding, marker, msg in (
            (lhs, ",", pair), ("let (a,b) =", ",", pair),
            ("let pair =", "let", single), ("let mut pair :=", "let", single), ("mut pair =", "mut", single),
        ):
            header = f" {keyword} {binding} item:"
            value = "a+b" if marker == "," else "pair.0+pair.1"
            path.write_text(head + header + f"\n  return {value}\n 0\n", encoding="utf-8")
            row = {"level": "error", "code": "E010", "file": path.name, "line": head.count("\n") + 1,
                   "col": header.index(marker) + 1, "msg": msg}
            for cli in tools:
                result = run(cli, ["check", "--json", "--fix", "--dry-run"], path, env)
                if result.returncode != 1 or json.loads(result.stdout) != {"ok": False, "errors": [row]}:
                    raise AssertionError((cli, header, result))
        body = f" {keyword} pair = item:\n  a, b = pair\n  if (a,b).0==17: return a+b\n  return 1\n 0\n"
        path.write_text(head + body, encoding="utf-8")
        for cli in tools:
            result = run(cli, ["run", "-t", "interp"], path, env)
            if result.returncode != 42 or result.stderr:
                raise AssertionError((cli, body, result))


def unpack_parens(tools, path, env):
    raw = (PREAMBLE + "\t( a,\tb ) = pair()\n\t_=a+b\n").replace("\n", "\r\n").encode()
    old = b"( a,\tb )"
    start = raw.index(old)
    edit = {"file": path.name, "p": [start, start + len(old)], "s": "a,\tb"}
    for cli in tools:
        path.write_bytes(raw)
        preview = run(cli, ["check", "--json", "--fix", "--dry-run"], path, env)
        if preview.returncode != 1 or json.loads(preview.stdout).get("edits") != [edit] or path.read_bytes() != raw:
            raise AssertionError((cli, preview))
        fixed = run(cli, ["check", "--json", "--fix", "--atomic"], path, env)
        if fixed.returncode or path.read_bytes() != raw.replace(old, b"a,\tb"):
            raise AssertionError((cli, fixed))
        for lhs in (" (a,\n  b)", " if true: (a,b)"):
            path.write_text(PREAMBLE + lhs + " = pair()\n", encoding="utf-8")
            preview = run(cli, ["check", "--json", "--fix", "--dry-run"], path, env)
            if preview.returncode != 1 or json.loads(preview.stdout).get("edits"):
                raise AssertionError((cli, preview))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    pair = (args.qqc.resolve(), args.qq.resolve())
    with tempfile.TemporaryDirectory(prefix="qq-use-unpack-") as tmp:
        condition_bindings(pair, Path(tmp), env)
        unpack_parens(pair, Path(tmp) / "unpack.qq", env)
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
        for name, source in (("owning", OWNERS), ("contextual", CONTEXTUAL), ("let_name", LET_NAME)):
            path = Path(tmp) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            for cli, flags in ((pair[0], []), (pair[1], ["--strict-borrows"])):
                result = run(cli, ["run", "-t", "interp", *flags], path, env)
                assert result.returncode == 0, (cli, name, result)
    print("PASS paired use destructuring diagnostics and cleanup controls")


if __name__ == "__main__":
    main()
