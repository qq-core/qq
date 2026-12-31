#!/usr/bin/env python3
"""Normal returns run postconditions. Error exits only run cleanup."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
OPTION = "probe() ?bool: none\n"
ERRORS = "probe() bool!bad(byte)|gone: fail bad(1)\n"
BAD = (
    ("?", OPTION + "f() ?uint ens probe()?: 1"),
    ("?", OPTION + "f() ?uint ens (if true { probe()? } else { false }): 1"),
    ("?", "read() ?bool!bad: none\nf() ?uint!bad ens (read()?)?: 1"),
    ("return", OPTION + "f<T>(x T) T ens (probe() else return x): x\nmain(): _=f(1)"),
    ("return", "extern f(x uint) uint uses mem ens (if x>0 { return x } else { true })"),
)

GOOD = OPTION + ERRORS.replace("probe", "read") + """apply(f Fn() bool) bool: f()
ok(x uint) uint ens apply(|| { if x==0: return false; true }): x
covered() uint ens (read() catch { gone: true bad(n): n==1 }?): 1
local() uint ens ((move || { read()? })() !_: true): 1
fallback() uint ens (probe() ?? true): 1
!unknown() bool: true
all_tags() uint ens (unknown() !_: true): 1
propagate() uint!bad(byte) ens (read() catch { gone: true }?): 1
stop() uint!stop ens (probe() else fail stop): 1
before() ?uint req (probe()?): 1
after() ?bool: probe()?
struct Range: limit uint
Range.pick(x uint) uint ens ret<=limit && ret<=x && ret<=bound:
 bound=limit
 if x<limit: return x
 limit
take_if(pass bool) uint!missing ens ret==candidate:
 pass else missing
 candidate=1
 candidate
choose(stop bool) uint uses panic ens ret==candidate:
 if stop: return trap()
 candidate=1
 candidate
FLAG=true
get(f fn() bool) bool: f()
read_flag(x bool=FLAG) bool: x
identity<T>(x T) T: x
scope(first bool) uint ens get(|| FLAG) && read_flag() && (identity<bool>)(true):
 if first: return 1
 FLAG bool=false
 identity bool=false
 2
nested(first bool) uint ens apply(|| get(|| FLAG) && (identity<bool>)(ret>0)):
 if first: return 1
 FLAG bool=false
 identity bool=false
 2
pair() (bool,bool): (true,true)
local_pair(first bool) uint ens apply(|| {valid,_=pair();valid}):
 if first: return 1
 valid=false
 2
"""


def check(tool, source, path):
    path.write_text(source)
    result = subprocess.run([tool, "check", "--json", path.name], cwd=path.parent,
                            capture_output=True, text=True, timeout=15)
    assert result.returncode in (0, 1) and not result.stderr, (tool, result)
    doc = json.loads(result.stdout)
    assert doc["ok"] == (result.returncode == 0), doc
    return [(e["code"], e["line"], e["col"], e["msg"]) for e in doc.get("errors", ())]


# Propagating an error in defer would itself create E116.
def check_repair(tool, path):
    for scope, body in (
        (None, "read() bool!bad: fail bad\nf() bool ens read(): true"),
        ("defer", "read() ?bool!bad: fail bad\nf(): defer { _=(read() else { false }) }"),
        ("defer", "!read() bool: true\nf(): defer assert(read())"),
        (None, "read() bool!bad: fail bad\nf() bool ens ((move || { read() })() !_: true): true"),
    ):
        path.write_text(body + "\n")
        result = subprocess.run([tool, "check", "--fix", "--dry-run", "--json", path.name],
                                cwd=path.parent, capture_output=True, text=True, timeout=15)
        assert result.returncode == 1 and not result.stderr, result
        doc = json.loads(result.stdout)
        error, = doc["errors"]
        assert error["code"] == "E112" and "'catch'" in error["msg"], doc
        if scope:
            assert f"'{scope}'" in error["msg"] and not error.get("fix") and not doc.get("edits"), doc
        else:
            # An error can still leave a postcondition or a nested callback.
            assert error.get("fix") and doc.get("edits"), doc


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    ap.add_argument("--qqc", type=Path, default=ROOT / "target/release/qqc")
    args = ap.parse_args()
    tools = [args.qqc.resolve(), args.qq.resolve()]
    with tempfile.TemporaryDirectory(prefix="qq-post-") as temp:
        path = Path(temp) / "post.qq"
        for op, source in BAD:
            left, right = (check(tool, source + "\n", path) for tool in tools)
            assert left == right and len(left) == 1, (source, left, right)
            code, line, _, message = left[0]
            assert code == "E116" and line == source[:source.index(" ens ")].count("\n") + 1, left
            assert "'ens'" in message and op in message, left
        # Each successful exit can run ens before the body declaration.
        source = """pick(first bool) uint ens allowed:
 if first: return 1
 allowed=true
 2
take(item ?uint) ?uint ens ready:
 value=item?
 ready=true
 value
give(pass bool) uint ens valid:
 pass else return 0
 valid=true
 1
shadow(first bool, limit uint) uint ens ret<=limit:
 if first: return limit
 limit uint=1
 0
apply(f Fn() bool) bool: f()
captured(first bool) uint ens apply(|| present):
 if first: return 1
 present=true
 2
written(first bool) uint ens (if first {done=true;true} else {true}):
 if first: return 1
 done=false
 2
rank(first bool) uint ens a && b:
 if first: return 1
 a bool=true
 b bool=true
 a bool=false
 2
identity<T>(x T) T: x
nested(first bool) uint ens apply(|| apply(|| (identity<bool>)(ready))):
 if first: return 1
 identity bool=false
 ready=true
 2
copied(first,identity bool) uint ens (move || {(identity<bool>)(true)})():
 if first: return 1
 identity bool=false
 2
"""
        for tool in tools:
            errors = check(tool, source, path)
            if errors != [
                ("E116", 1, 27, "'ens' can run before 'allowed' is defined"),
                ("E116", 5, 28, "'ens' can run before 'ready' is defined"),
                ("E116", 9, 26, "'ens' can run before 'valid' is defined"),
                ("E116", 13, 41, "'ens' can run before 'limit' is defined"),
                ("E116", 18, 31, "'ens' can run before 'present' is defined"),
                ("E116", 22, 31, "'ens' can run before 'done' is defined"),
                ("E116", 26, 27, "'ens' can run before 'b' is defined"),
                ("E116", 33, 29, "'ens' can run before 'ready' is defined"),
                ("E116", 38, 38, "'ens' can run before 'identity' is defined"),
            ]:
                raise AssertionError((tool, errors))
            errors = check(tool, GOOD, path)
            if errors:
                raise AssertionError((tool, errors))
            check_repair(tool, path)
    print("PASS postcondition exits and handled paths in both compilers")


if __name__ == "__main__":
    main()
