#!/usr/bin/env python3
"""Check leading dereferences inside callbacks passed inline."""

import argparse
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]

APPLY = "apply(f Fn(*uint) uint,p *uint) uint: f(p)\n"
PRODUCT = """apply(f Fn() uint) uint: f()
twice(n uint) uint: 2*n
main() uses alloc panic:
 result=apply(|| {
  n=twice(2) *
   3
  return n
 })
 assert(result==12)
"""

CASES = {
    "tail_deref": APPLY + """
main() uses alloc panic:
 value=0
 result=apply(|p| {
  *p+=1
  *p
 },&value)
 assert(result==1&&value==1)
""",
    "trailing_operator": PRODUCT,
    "nested_frame": APPLY + """
main() uses alloc panic:
 value=0
 result=apply(|p| {
  scratch=0
  *p+=2 *
   apply(|q| {
    *q+=5
    *q
   },&scratch)
  *p
 },&value)
 assert(result==10&&value==10)
""",
    "nested_delimiters": APPLY + """
struct Pair: a,b uint
sum(pair Pair) uint: pair.a+pair.b
main() uses alloc panic:
 value=0
 result=(apply(|p| {
  *p+=(4
   *2)
  extra=sum(Pair{a=2
   *3 b=4})
  a=[0,0,4]
  chosen=a?[1
   *2] ?? 0
  bonus=match true {
   true: 2
    *3
   false: 0
  }
  *p+=extra+chosen+bonus
  *p
 },&value)
 +2)
 assert(result==30&&value==28)
""",
    "interpolation": APPLY + '''
main() uses alloc panic:
 value=0
 rendered=f"{apply(|p| {
  *p+=6*7
  *p
 },&value)}"
 assert(rendered=="42"&&value==42)
''',
}


def run(exe: Path, cwd: Path, settings: dict[str, str], *args: str) -> subprocess.CompletedProcess:
    return subprocess.run([exe, *args], cwd=cwd, env=settings, capture_output=True, timeout=20)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq, qqc = args.qq.resolve(), args.qqc.resolve()
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-closure-statement-line-") as raw:
        cwd = Path(raw)
        for name, source in CASES.items():
            path = cwd / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            for compiler in (qqc, qq):
                result = run(compiler, cwd, env, "run", "-t", "interp", path.name)
                assert (result.returncode, result.stdout, result.stderr) == (0, b"", b""), (name, result)

        # A leading star begins a statement at this depth. The legacy product needs grouping.
        legacy = cwd / "legacy.qq"
        legacy.write_text(PRODUCT.replace("twice(2) *\n   3", "twice(2)\n  * 3"), encoding="utf-8")
        for compiler in (qqc, qq):
            result = run(compiler, cwd, env, "check", legacy.name)
            assert result.returncode == 1 and b"error[E116]" in result.stderr, result

        path = cwd / "tail_deref.qq"
        formatted = cwd / "formatted.qq"
        for mode in ("canon", "pretty", "dense"):
            result = run(qq, cwd, env, "fmt", f"--{mode}", path.name)
            assert result.returncode == 0 and not result.stderr and result.stdout, result
            formatted.write_bytes(result.stdout)
            for compiler in (qqc, qq):
                result = run(compiler, cwd, env, "run", "-t", "interp", formatted.name)
                assert (result.returncode, result.stdout, result.stderr) == (0, b"", b""), (mode, result)
    print("PASS braced callback statements, multiplication and formatter round trips in Stage 0 and Selfhost")


if __name__ == "__main__":
    main()
