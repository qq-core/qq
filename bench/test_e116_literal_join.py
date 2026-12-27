#!/usr/bin/env python3
"""Check literal joins offer a repair for each string type."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
LITERAL = "cannot join string literals with '+'. Use one literal for str or interpolate both in 'f\"{a}{b}\"' for str.Buf (uses alloc)"
DYNAMIC = "'+' can't join byte views. Use 'f\"{a}{b}\"' for a str.Buf (uses alloc)"
CASES = (
    ('matches(x str) bool: x=="ab"\nmain(): _=matches((@"a") + "b")\n', LITERAL),
    ('join() str: @r"a\\n" + "b\\n"\n', LITERAL),
    ('main() int uses alloc:\n s=@"hello " + "world"\n s.as_str().len as int\n', LITERAL),
    ('join() str.Buf uses alloc: @"hello " + "world"\n', LITERAL),
    ('join() str.Buf uses alloc: @"{" + "name}"\n', LITERAL),
    ('join(x str) str: @x + "b"\n', DYNAMIC),
    ('join(x str) str: @"a" + x\n', DYNAMIC),
    ('join() str: @"ab"[..] + "c"\n', DYNAMIC),
    ('join() str: @"a" - "b"\n', "arithmetic and bitwise operators require numeric operands"),
    ('join(x ?str) str: @x + "b"\n', "unwrap the optional with 'if x = opt:' or use '(opt ?? fallback)'"),
)
REPAIR = '''matches(x str) bool: x=="ab"
join() str: "a\\\\nb\\n"
owned() str.Buf uses alloc: f"{"{"}{"name}"}"
main() int uses alloc:
 s=join()
 b=owned()
 if matches("ab") && s.len==5 && s[1]==92 && s[4]==10 && b.as_str()=="{name}": 0 else: 1
'''


def verify(compilers: tuple[Path, Path], source: Path) -> None:
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(compiler: Path, *flags: str):
        return subprocess.run([compiler, *flags, source.name], cwd=source.parent, env=settings,
                              capture_output=True, text=True, timeout=20)

    for marked, message in CASES:
        offset = marked.index("@")
        line = marked.count("\n", 0, offset) + 1
        col = offset - marked.rfind("\n", 0, offset)
        source.write_text(marked.replace("@", "", 1), encoding="utf-8")
        for compiler in compilers:
            for flags in ((), ("--safety-cfg-cutover",)):
                result = run(compiler, "check", "--json", *flags)
                report = json.loads(result.stdout)
                actual = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in report["errors"]]
                assert result.returncode == 1 and not result.stderr and not report["ok"], (compiler, result)
                assert actual == [("E116", source.name, line, col, message)], (compiler, marked, actual)
    source.write_text(REPAIR, encoding="utf-8")
    for compiler in compilers:
        result = run(compiler, "run", "-t", "interp")
        assert result.returncode == 0, (compiler, result)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-literal-join-") as directory:
        verify((args.qqc.resolve(), args.qq.resolve()), Path(directory) / "join.qq")
    print("PASS literal join advice, operand controls and byte-equivalent repair")


if __name__ == "__main__":
    main()
