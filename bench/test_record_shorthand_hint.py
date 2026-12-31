#!/usr/bin/env python3
"""Check when a comma can separate shorthand from an inline else branch."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
BRANCH = "incompatible branch types: expected 'uint', got 'void'"
MISMATCH = "type mismatch: expected 'uint', got 'void'"
HINT = "is a record field, add a comma before it"

RATE = """import std/vec

struct Rate: model,size uint, tiers vec.Vec<uint>

make(model,size uint) Rate uses alloc:
 tiers=vec.new<uint>()
 return Rate{=model size=if model==2: size else: 0 =tiers}

main() uses alloc:
 use rate=make(2,50)
 assert(rate.size==50 && rate.tiers.len==0)
"""


def row(literal, field="uint", sink="1", result="r.a*10+r.b+r.c"):
    return f"""struct Row: a {field}, b,c uint
one(n uint) uint: n
sink() {field}: {sink}

main() int:
 x uint=3
 b uint=7
 d uint=9
 r=Row{{{literal}}}
 ({result}) as int
"""


def expect_equal(actual, expected, label):
    if actual != expected:
        raise AssertionError(f"{label}\nexpected {expected!r}\nactual   {actual!r}")


def position(source, anchor):
    rows = source.splitlines()
    line, text = next((i, text) for i, text in enumerate(rows, 1) if anchor in text)
    return line, len(text[:text.index(anchor)].encode()) + 1


def verify(compilers, std, scratch):
    fixture = scratch / "main.qq"
    (scratch / "model.qq").write_text("struct Private: a,_b uint\nstruct Readonly: a uint, readonly b uint\n",
                                     encoding="utf-8")
    settings = {
        "HOME": str(scratch), "PATH": os.defpath, "QQ_STD": str(std), "QQ_NO_CACHE": "1",
    }

    def run(exe, *args):
        proc = subprocess.run([exe, *args, fixture.name], cwd=scratch, env=settings,
                              capture_output=True, text=True, timeout=30)
        return proc.returncode, proc.stdout, proc.stderr

    def errors(source, *opts):
        fixture.write_text(source, encoding="utf-8")
        results = [run(exe, "check", "--json", *opts) for exe in compilers]
        expect_equal(results[1], results[0], ("frontend parity", opts, source))
        status, stdout, stderr = results[0]
        data = json.loads(stdout)
        expect_equal((status, stderr, data["ok"]), (1, "", False), (opts, source))
        return data["errors"]

    def execute(source, expected):
        fixture.write_text(source, encoding="utf-8")
        for exe in compilers:
            expect_equal(run(exe, "run", "-t", "interp"), (expected, "", ""), (exe, source))

    # One spelling is a valid assignment when the surrounding field is void.
    same = "a=if false: sink() else: x =b"
    execute(row(same, "void", "return", "x*10+r.b"), 70)
    adjacent = row("a=if false: 1 else: x =b // before the next field\n =c")
    adjacent = adjacent.replace(" d uint=9", " c uint=9", 1)
    early = row("a=if false: return 0 elif false: return 1 else: x =b")
    nested = row("a=if false: 5 else: if false: return 0 else: x =b")
    for source, anchor, field, codes, result in (
        (RATE, "0 =tiers", "tiers", ["E114", "E116", "E116"], 0),
        (row(same, result="x*10+r.b"), "x =b", "b", ["E116"], 37),
        (row('if "λ".len==0: one(3) else: one(4)\t=b'), "one(4)\t=b", "b", ["E114", "E116"], 47),
        (row("a=if false: 1 else: if false: 2 else: x =b c=5"), "x =b", "b", ["E116"], 42),
        (row("a=if false: 1 else: (if true: 3 else: 4) =b"), "(if true: 3 else: 4) =b", "b", ["E114", "E116"], 37),
        (adjacent, "x =b", "b", ["E116"], 46),
        (early, "if false: return 0", "b", ["E116"], 37),
        (nested, "if false: return 0", "b", ["E116"], 37),
    ):
        message = f"{MISMATCH if source == early else BRANCH}. If '={field}' {HINT}"
        line, col = position(source, anchor)
        for opts in ((), ("--safety-cfg-cutover",)):
            rows = errors(source, *opts)
            expect_equal([d["code"] for d in rows], codes, ("diagnostic codes", opts, source))
            expect_equal([(d["line"], d["col"], d["msg"]) for d in rows if HINT in d["msg"]],
                         [(line, col, message)], ("branch hint", opts, source))
        for exe in compilers:
            for opts in ((), ("--compact",)):
                status, out, err = run(exe, "check", *opts)
                expect_equal((status, (out + err).count(message)), (1, 1), (exe, opts, out, err))
        index = source.index("=" + field, source.index(anchor))
        execute(source[:index].rstrip() + ", " + source[index:], result)

    normal = row("a=if false: 5 else: x =b", result="r.a")
    for source in (
        early.replace("elif false: return 1", "elif false: noop()") + "noop(): return\n",
        normal.replace("x =b", "false =b"),
        normal.replace("b uint=7", "b=false"),
        normal.replace("b uint=7", "z uint=7"),
        normal.replace("b,c uint", "b bool, c uint"),
    ):
        rows = errors(source)
        expect_equal(rows[-1]["msg"], MISMATCH if "noop()" in source else BRANCH, source)

    for inline in ("true else: x =b", "noop() else: if false: 5 else: x =b"):
        source = normal.replace("5 else: x =b", inline) + "noop(): return\n"
        rows = errors(source)
        expect_equal([d["code"] for d in rows], ["E116", "E116"], inline)
        expect_equal([d for d in rows if HINT in d["msg"]], [], inline)

    for literal, codes in (
        ("a=if false: x =b else: 0", ["E116"]),
        ("a=if false: 1 else { if true: 3 else: x =b }", ["E116"]),
        ("a=if false: 1 else: x =b+1", ["E116"]),
        ("a=if false: 1 else: x = b", ["E116"]),
        ("a=if false: 1 else: x=b", ["E116"]),
        ("a=if false: 1 else: x =d", ["E116"]),
        ("a=if false: 1 else: (_) =b", ["E116"]),
        ("a=if false: 1 else: x =b, b=8", ["E116"]),
        ("a=if false: 1 else: x =b, 8", ["E116"]),
    ):
        rows = errors(row(literal))
        expect_equal([d["code"] for d in rows], codes, literal)
        expect_equal([d for d in rows if HINT in d["msg"]], [], literal)

    controls = [row("a=if false: 1 else: fresh =b")]
    for record, field in (("Private", "_b"), ("Readonly", "b")):
        controls.append(f"import model\nmain():\n x uint=3\n {field} uint=7\n"
                        f" _=model.{record}{{a=if false: 1 else: x ={field}}}\n")
    for source in controls:
        expect_equal([d["msg"] for d in errors(source)], [BRANCH], source)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-record-shorthand-") as temp:
        verify((args.qqc.resolve(), args.qq.resolve()), args.std.resolve(), Path(temp))
    print("record shorthand hint and assignment controls pass")


if __name__ == "__main__":
    main()
