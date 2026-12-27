"""Exercise function-style byte views in the checker and native compiler."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


SOURCE = """letters(first byte) byte[3]: [first, 'b', 'c']
plus(n uint) uint: n+1
through_binding(str fn(uint) uint) uint: str(4)

main() int:
 data=letters('a')
 text=str(data)
 mutable=bytes(letters('z'))
 mutable[1]='x'
 assert(text=="abc" && str(mutable)=="zxc")
 assert(str(letters('q'))=="qbc")
 assert(through_binding(plus)==5)
 0
"""


def run(exe, source, *argv):
    return subprocess.run(
        [exe, *argv, source], cwd=source.parent, capture_output=True, text=True, timeout=60,
        env=dict(os.environ, QQ_NO_CACHE="1", QQ_STD=str(Path(__file__).resolve().parents[1] / "std")),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=lambda name: Path(name).resolve(), required=True)
    parser.add_argument("--qqc", type=lambda name: Path(name).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-cast-calls-") as temp:
        root = Path(temp)
        source = root / "cast.qq"
        source.write_text(SOURCE, encoding="utf-8")
        bad = root / "arity.qq"
        bad.write_text('main(): _=str("a","b")\n', encoding="utf-8")
        for exe in (args.qqc, args.qq):
            for target in ("native", "interp"):
                result = run(exe, source, "run", "--release", "-t", target)
                assert result.returncode == 0, (exe, target, result.stdout, result.stderr)
            for mode in ((), ("--safety-cfg-cutover",)):
                result = run(exe, source, "check", "--json", *mode)
                assert result.returncode == 0, (exe, mode, result.stdout, result.stderr)
                result = run(exe, bad, "check", "--json", *mode)
                assert result.returncode == 1, (exe, mode, result.stdout, result.stderr)
                assert [error["code"] for error in json.loads(result.stdout)["errors"]] == ["E111"]
    print("Function-style byte views agree in both compilers")


if __name__ == "__main__":
    main()
