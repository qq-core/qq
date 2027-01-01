# SPDX-License-Identifier: Apache-2.0
"""Check record defaults and contract clauses in text and JSON signatures."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


RECORDS = "struct Range: start, end uint\nstruct Config: range Range\n"
INPUTS = {
    "nested": ".{range=.{start=1+1,end=7}}",
    "empty": ".{}",
    "positional": ".{.{2,7}}",
    "named": "Config{range=.{start=2,end=7}}",
    "generic": ".{range=Range{start=2,end=7}}",
    "optional": ".{}",
}
EXPECTED = {
    "nested": ".{range=.{start=(1 + 1), end=7}}",
    "empty": ".{}",
    "positional": ".{.{2, 7}}",
    "named": "Config{range=.{start=2, end=7}}",
    "generic": ".{range=Range{start=2, end=7}}",
    "optional": ".{}",
}


CONTRACTS = '''extern probe(n uint) uint req ( n < 9 ) && n > 0 ens ret < 9
head(a,b uint) uint req ( a < 9 ) && b < 8 ens ret < 9: a
range(s []uint,a,b uint) uint req 0 <= a < b <= s.len req s[a] in (1,2) ens ret < 9: s[a]
limit(s str) bool req ( s != "))" ) && s.len > 0 ens ret: true
generic<T>(x T,n uint) T req ((n < 9)): x
choices(v uint) bool req ( if v > 3 { true } else { false } ) && v < 10: true
bound(a,b ?uint) bool req if u=a { u>0 } elif v=b { v>1 } else { false }: true
struct Limit: value uint
Limit.clip(n uint) uint req n>value: n
body(n uint) uint {
 req n>0
 ens ret>=n
 n
}
plain() uint: 7
'''

SOURCE_CLAUSES = {
    'probe': {'req': ['( n < 9 ) && n > 0'], 'ens': ['ret < 9']},
    'head': {'req': ['( a < 9 ) && b < 8'], 'ens': ['ret < 9']},
    'range': {'req': ['0 <= a < b <= s.len', 's[a] in (1,2)'], 'ens': ['ret < 9']},
    'limit': {'req': ['( s != "))" ) && s.len > 0'], 'ens': ['ret']},
    'generic': {'req': ['((n < 9))']},
    'choices': {'req': ['( if v > 3 { true } else { false } ) && v < 10']},
    'bound': {'req': ['if u=a { u>0 } elif v=b { v>1 } else { false }']},
    'Limit.clip': {'req': ['n>value']},
    'body': {'req': ['n>0'], 'ens': ['ret>=n']},
    'plain': {},
}

RENDERED_CLAUSES = {
    'probe': {'req': ['(n < 9) && (n > 0)'], 'ens': ['ret < 9']},
    'choices': {'req': ['(if (v > 3) { true } else { false }) && (v < 10)']},
    'head': {'req': ['(a < 9) && (b < 8)'], 'ens': ['ret < 9']},
    'range': {'req': ['0 <= a < b <= s.len', 's[a] in (1, 2)'], 'ens': ['ret < 9']},
    'limit': {'req': ['(s != "))") && (s.len > 0)'], 'ens': ['ret']},
    'generic': {'req': ['n < 9']},
    'bound': {'req': ['if u = a { (u > 0) } elif v = b { (v > 1) } else { false }']},
    'Limit.clip': {'req': ['n > value']},
    'body': {'req': ['n > 0'], 'ens': ['ret >= n']},
    'plain': {},
}


def source(defaults):
    rows = []
    for name, value in defaults.items():
        head = "generic<T>(value T, " if name == "generic" else f"{name}("
        ty = "?Config" if name == "optional" else "Config"
        rows.append(f"{head}c {ty}={value}) uint: 0\n")
    return RECORDS + "".join(rows)


def run(compiler, root, *args):
    result = subprocess.run(
        [compiler, *args], cwd=root, env=dict(os.environ, QQ_NO_CACHE="1"),
        capture_output=True, text=True, timeout=30,
    )
    if result.returncode or result.stderr:
        raise AssertionError((compiler, args, result.returncode, result.stderr, result.stdout))
    return result.stdout


def defaults_from_json(compiler, root, file, *flags):
    output = run(compiler, root, "sigs", "--json", "--no-deps", *flags, file)
    module, = json.loads(output)["modules"]
    return {f["name"]: f["params"][-1]["default"] for f in module["fns"]}


def verify_defaults(compiler, root):
    actual = defaults_from_json(compiler, root, "api.qq")
    layout = defaults_from_json(compiler, root, "api.qq", "--layout")
    if actual != EXPECTED or layout != EXPECTED:
        raise AssertionError((compiler, actual, layout, EXPECTED))
    text = run(compiler, root, "sigs", "--no-deps", "api.qq")
    if "empty(c Config = .{}) uint" not in text.splitlines():
        raise AssertionError((compiler, text))
    (root / "roundtrip.qq").write_text(source(actual), encoding="utf-8")
    run(compiler, root, "check", "roundtrip.qq")
    roundtrip = defaults_from_json(compiler, root, "roundtrip.qq")
    if roundtrip != EXPECTED:
        raise AssertionError((compiler, roundtrip, EXPECTED))


def verify_clauses(compiler, source, expected, *flags, module=None, titles=None):
    def sigs(*options):
        return run(compiler, source.parent, "sigs", "--pub", "--no-std", *options, *flags, source)

    modules = json.loads(sigs("--json"))["modules"]
    row, = (m for m in modules if m["name"] == (module or source.stem))
    declarations = [f for group in ("fns", "externs") for f in row.get(group, ())]
    text = sigs().splitlines()
    for name, clauses in expected.items():
        fn, = (f for f in declarations if f["name"] == name)
        actual = {k: fn[k] for k in ("req", "ens") if k in fn}
        if actual != clauses:
            raise AssertionError((compiler, name, clauses, actual))
        title = (titles or {}).get(name, name)
        line, = (s for s in text if s.removeprefix("extern ").startswith((title + "(", title + "<")))
        tail = "".join(f" {k} {v}" for k in ("req", "ens") for v in clauses.get(k, ()))
        head = line.removesuffix(tail)
        if not line.endswith(tail) or " req " in head or " ens " in head:
            raise AssertionError((compiler, name, tail, line))


def verify_specializations(qqc, root):
    (root / 'main.qq').write_text('''import tags
main() uint:
 left=tags.Tag<uint>.Some(3)
 right=tags.Tag<u8>.Some(u8(2))
 left.cap(3) + right.cap(4)
''', encoding='utf-8')
    (root / 'tags.qq').write_text('''enum Tag<T>: Some(T), End
Tag<T>.cap(n uint) uint req ( n < 9 ) ens ((ret < 9)): n
''', encoding='utf-8')
    clauses = {'req': ['( n < 9 )'], 'ens': ['((ret < 9))']}
    expected = dict.fromkeys(('Tag.cap', 'Tag$u64.cap', 'Tag$u8.cap'), clauses)
    verify_clauses(qqc, root / "main.qq", expected, module="tags", titles={"Tag.cap": "Tag<T>.cap"})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path, required=True)
    parser.add_argument("--std", type=Path, default=Path("std"))
    args = parser.parse_args()
    os.environ["QQ_STD"] = str(args.std.resolve())
    qqc, qq = args.qqc.resolve(), args.qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-sigs-record-defaults-") as tmp:
        root = Path(tmp)
        (root / "api.qq").write_text(source(INPUTS), encoding="utf-8")
        (root / "clauses.qq").write_text(CONTRACTS, encoding="utf-8")
        for compiler, clauses in ((qqc, SOURCE_CLAUSES), (qq, RENDERED_CLAUSES)):
            verify_defaults(compiler, root)
            verify_clauses(compiler, root / "clauses.qq", clauses, "--no-deps")
        verify_specializations(qqc, root)
    print("Record defaults round-trip and signature clauses match in text and JSON")


if __name__ == "__main__":
    main()
