"""Check field calls, exact diagnostics, and the suggested reads in both compilers."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]


def field(ty="uint"):
    return f"cannot call value of type '{ty}' (read the field without '()')"


CASES = (
    ("vec", "import std/vec\nmain() uses alloc:\n v=vec.new<uint>()\n _=v.len()\n",
     (4, 4, "E110", field())),
    ("record", "struct Counter: count uint\nread(v Counter) uint: v.count()\n",
     (2, 23, "E110", field())),
    ("str", 'main():\n s="ab"\n _=s.len()\n',
     (3, 4, "E110", field())),
    ("array", "main():\n a uint[2]=[1,2]\n _=a.len()\n",
     (3, 4, "E110", field())),
    ("slice", "read(s const []uint) uint: s.len()\n",
     (1, 28, "E110", field())),
    ("tuple", "read(v (uint,bool)) uint: (v.0)()\n",
     (1, 27, "E110", field())),
    ("pointer", 'main() uses mem:\n s="ab"\n _=s.ptr()\n',
     (3, 4, "E110", field("const *byte"))),
    ("value_arg", "struct Counter: count uint\nread(v Counter) uint: v.count(1)\n",
     (2, 23, "E110", "cannot call value of type 'uint'")),
    ("type_arg", "struct Counter: count uint\nread(v Counter) uint: v.count<uint>()\n",
     (2, 23, "E110", "cannot call value of type 'uint'")),
    ("builtin_value_arg", 'read() uint: "ab".len(3)\n',
     (1, 14, "E110", "cannot call value of type 'uint'")),
    ("builtin_type_arg", 'read() uint: "ab".len<uint>()\n',
     (1, 19, "E109", "type 'str' has no method 'len'")),
    ("local", "read(n uint) uint: n()\n",
     (1, 20, "E110", "cannot call value of type 'uint'")),
)

REPAIR = """import std/vec

struct Counter: count uint
Counter.len() uint: count

struct Listener: len fn() uint
one() uint: 1

main() uses alloc mem:
 v=vec.new<uint>()
 s="ab"
 a uint[2]=[1,2]
 _=s.ptr
 m=Counter{1}
 listener=Listener{one}
 assert(v.len==0 && s.len==2 && a.len==2 && a[..].len==2)
 assert(m.count==1 && m.len()==1 && listener.len()==1 && (m.count,false).0==1)
"""


def verify(exes, scratch, std):
    options = dict(cwd=scratch, capture_output=True, text=True, timeout=60,
                   env=dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1"))

    def run(exe, *args):
        result = subprocess.run([str(exe), *args], **options)
        return result.returncode, result.stdout, result.stderr

    for name, source, expected in CASES:
        filename = f"{name}.qq"
        (scratch / filename).write_text(source, encoding="utf-8")
        for flags in ((), ("--safety-cfg-cutover",)):
            results = [run(exe, "check", "--json", *flags, filename) for exe in exes]
            assert all(result == results[0] for result in results), (name, flags, results)
            status, stdout, stderr = results[0]
            data = json.loads(stdout)
            rows = [(d["line"], d["col"], d["code"], d["msg"]) for d in data["errors"]]
            assert (status, stderr, data["ok"], rows) == (1, "", False, [expected]), (name, flags, rows)
            results = [run(exe, "check", "--compact", *flags, filename) for exe in exes]
            assert all(result == results[0] for result in results), (name, flags, results)
            assert results[0][0] == 1 and expected[-1] in "".join(results[0][1:]), (name, flags, results)

    (scratch / "api.qq").write_text("struct R: n,_n uint\nstruct Outer: _r R\n", encoding="utf-8")
    (scratch / "hidden.qq").write_text(
        "import api\nf(v api.R) uint: v._n()\ng(v api.Outer) uint: v._r.n()\n", encoding="utf-8"
    )
    for flags in ((), ("--safety-cfg-cutover",)):
        results = [run(exe, "check", "--json", *flags, "hidden.qq") for exe in exes]
        assert all(result == results[0] for result in results), (flags, results)
        status, stdout, stderr = results[0]
        data = json.loads(stdout)
        rows = [(d["line"], d["code"], d["msg"]) for d in data["errors"]]
        assert (status, stderr, data["ok"], rows) == (1, "", False, [
            (2, "E113", "'_n' is private to module 'api'"),
            (2, "E110", "cannot call value of type 'uint'"),
            (3, "E113", "'_r' is private to module 'api'"),
            (3, "E110", "cannot call value of type 'uint'"),
        ]), (flags, results)

    (scratch / "ptr_effect.qq").write_text('main(): _="x".ptr()\n', encoding="utf-8")
    for flags in ((), ("--safety-cfg-cutover",)):
        results = [run(exe, "check", "--json", *flags, "ptr_effect.qq") for exe in exes]
        assert all(result == results[0] for result in results), (flags, results)
        status, stdout, stderr = results[0]
        data = json.loads(stdout)
        rows = [(d["code"], d["msg"]) for d in data["errors"]]
        assert (status, stderr, data["ok"], rows) == (1, "", False, [
            ("E110", field("const *byte")),
            ("E105", "function 'main' performs undeclared effect(s): mem"),
        ]), (flags, results)
        assert data["errors"][1]["origin"] == {
            "file": "ptr_effect.qq", "line": 1, "col": 11,
            "reason": "accessing raw '.ptr' requires mem", "chain": ["main"],
        }, (flags, data)

    (scratch / "repair.qq").write_text(REPAIR, encoding="utf-8")
    for exe in exes:
        for flags in ((), ("--safety-cfg-cutover",)):
            result = run(exe, "check", "--json", *flags, "repair.qq")
            assert result[0] == 0 and json.loads(result[1])["ok"], (exe, flags, result)
        result = run(exe, "run", "-t", "interp", "repair.qq")
        assert result == (0, "", ""), (exe, result)
    print(f"PASS {len(CASES)} field call cases in JSON and compact, plus valid reads and calls")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-field-call-") as temporary:
        verify((args.stage0.resolve(), args.selfhost.resolve()), Path(temporary), args.std.resolve())


if __name__ == "__main__":
    main()
