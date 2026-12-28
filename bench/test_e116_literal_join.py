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
DYNAMIC = (
    "cannot join byte views with '+'. Use one literal for constants or 'f\"{a}{b}\"' at runtime (uses alloc). "
    "Bind or return the str.Buf and borrow with '.as_str()'. Without alloc, copy into a caller's buffer"
)
CASES = (
    ('matches(x str) bool: x=="ab"\nmain(): _=matches((@"a") + "b")\n', LITERAL),
    ('join() str: @r"a\\n" + "b\\n"\n', LITERAL),
    ('main() int uses alloc:\n s=@"hello " + "world"\n s.as_str().len as int\n', LITERAL),
    ('join() str.Buf uses alloc: @"hello " + "world"\n', LITERAL),
    ('join() str.Buf uses alloc: @"{" + "name}"\n', LITERAL),
    ('join(x str) str: @x + "b"\n', DYNAMIC),
    ('join(x str) ?str: return @"a" + x\n', DYNAMIC),
    ('join() str: @"ab"[..] + "c"\n', DYNAMIC),
    ('join(x str) str.Buf uses alloc: @x + "b"\n', DYNAMIC),
    ('join(a,b str) uint:\n s str=@a+b\n s.len\n', DYNAMIC),
    ('const A str="a"\nconst B str="b"\ntake(s str=@A+B) str: s\n', DYNAMIC),
    ('join() str: @"a" - "b"\n', "arithmetic and bitwise operators require numeric operands"),
    ('join(x ?str) str: @x + "b"\n', "unwrap the optional with 'if x = opt:' or use '(opt ?? fallback)'"),
)
REPAIR = '''matches(x str) bool: x=="ab"
join() str: "a\\\\nb\\n"
owned() str.Buf uses alloc: f"{"{"}{"name}"}"
combine(a,b str) str.Buf uses alloc: f"{a}{b}"
keep(x str) str: x
defaulted(x str="ab") str: x
main() int uses alloc:
 s=join()
 b=owned()
 c=combine("a","b")
 stored str=keep(c.as_str())
 if (matches(stored) && matches(f"{"a"}{"b"}") && defaulted()==stored &&
     s.len==5 && s[1]==92 && s[4]==10 && b.as_str()=="{name}"): 0 else: 1
'''
FIXED_STORAGE = '''join(a,b str,dst []byte) uint:
 for i..a.len: dst[i]=a[i]
 for i..b.len: dst[a.len+i]=b[i]
 a.len+b.len
main():
 dst byte[2]
 n=join("a","b",dst[..])
 assert(n==2 && dst[0]==97 && dst[1]==98)
'''


def verify(compilers: tuple[Path, Path], source: Path) -> None:
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")

    def run(compiler: Path, *flags: str):
        return subprocess.run([compiler, *flags, source.name], cwd=source.parent, env=settings,
                              capture_output=True, text=True, timeout=20)

    rows = [(marked, message, ()) for marked, message in CASES]
    rows += [(REPAIR, None, ()), (FIXED_STORAGE, None, ("--freestanding",))]
    for marked, message, extra in rows:
        expected = None
        if message is not None:
            offset = marked.index("@")
            line = marked.count("\n", 0, offset) + 1
            col = offset - marked.rfind("\n", 0, offset)
            expected = [("E116", source.name, line, col, message)]
            marked = marked.replace("@", "", 1)
        source.write_text(marked, encoding="utf-8")
        for compiler in compilers:
            for flags in ((), ("--safety-cfg-cutover",)):
                result = run(compiler, "check", "--json", *extra, *flags)
                if result.returncode != (0 if expected is None else 1) or result.stderr:
                    raise AssertionError((compiler, result))
                report = json.loads(result.stdout)
                actual = [(e["code"], e["file"], e["line"], e["col"], e["msg"]) for e in report.get("errors", [])]
                if report["ok"] != (expected is None) or actual != (expected or []):
                    raise AssertionError((compiler, flags, marked, actual, expected))
            if expected is None:
                result = run(compiler, "run", "-t", "interp")
                if result.returncode != 0:
                    raise AssertionError((compiler, result))


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-literal-join-") as directory:
        verify((args.qqc.resolve(), args.qq.resolve()), Path(directory).resolve() / "join.qq")
    print("PASS literal join advice, operand controls and byte-equivalent repair")


if __name__ == "__main__":
    main()
