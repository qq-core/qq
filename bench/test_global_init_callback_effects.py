"""Check initializer calls before callback lowering and after cleanup effects settle."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
NESTED = """mut result=measure(factory()())

pick(mode uint) uint:
 if mode==1: return wide()
 small byte=7
 uint(small)

factory():
 value=pick(1)
 move|| {value}

measure<T>(n T) uint:
 if T.size!=8: comptime_error("unexpected root capture width")
 uint(n)

wide():
 value=257
 outer=move|| {
  local=value
  inner=move|| {local}
  inner()
 }
 outer()

main() uses state: assert(result==257)
"""
CLEANUP = """struct Item: mark uint
Item.close() uses io: print_u(mark)

_relay(v uint) uint:
 item=Item{v+17}
 item.mark

blocked() uint!payload(uint): fail payload(0)
"""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check(compiler, work):
    src = work / "initializer.qq"
    options = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1", QQ_SELFHOST_STRICT="1")

    def run(program, command, *flags):
        src.write_text(program, encoding="utf-8")
        return subprocess.run(
            [compiler, command, "--warn-leaks", *flags, src.name],
            cwd=work, env=options, text=True, capture_output=True, timeout=30,
        )

    cases = (
        ("_relay(0)", ["_relay"]),
        ("blocked() catch payload(n): _relay(n)", ["__qq_init", "_relay"]),
    )
    cleanup_line = next(i for i, line in enumerate(CLEANUP.splitlines(), 1) if line.startswith(" item="))
    for flags in ((), ("--safety-cfg-cutover",)):
        result = run(NESTED, "check", "--json", *flags)
        report = json.loads(result.stdout)
        require(result.returncode == 0 and not result.stderr and report.get("ok") and not report.get("warnings"),
                (compiler, flags, result))
        if flags:
            cutover = report["safety_cfg_cutover"]
            require(cutover["complete"] and cutover["legacy_safety_runs"] == 0 and cutover["globals_checked"] == 1,
                    (compiler, cutover))
        for expression, chain in cases:
            program = CLEANUP + f"mut result={expression}\n"
            result = run(program, "check", "--json", *flags)
            errors = json.loads(result.stdout).get("errors", [])
            require(result.returncode == 1 and not result.stderr and len(errors) == 1,
                    (compiler, flags, expression, result))
            error, = errors
            require((error["code"], error["line"], error["col"]) == ("E105", CLEANUP.count("\n") + 1, 1),
                    (compiler, flags, expression, error))
            require("global 'result' initializer performs disallowed effect(s): io." in error["msg"], error)
            require(error["origin"] == dict(file=src.name, line=cleanup_line, col=2,
                                            reason="implicit cleanup calling 'Item.close' requires io", chain=chain),
                    (compiler, flags, expression, error))
    for flags in ((), ("--release",)):
        result = run(NESTED, "run", "-t", "interp", *flags)
        require((result.returncode, result.stdout, result.stderr) == (0, "", ""), (compiler, flags, result))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-initializer-effects-") as temp:
        for compiler in (args.stage0, args.selfhost):
            check(compiler.resolve(), Path(temp))
    print("PASS nested initializer callbacks and cleanup effects in both compilers")


if __name__ == "__main__":
    main()
