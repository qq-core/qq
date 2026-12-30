#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check safety policy exit status, scope and compatibility on both CLI entries."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def fixtures(root):
    for file, source in {
        "proved.qq": "main() uint ens ret == 1: 1\n",
        "unknown.qq": "main(v uint[2], i uint) uint: v[i]\n",
        "disproved.qq": "main() uint ens ret == 1: 0\n",
        "unchecked.qq": "main() uint: missing()\n",
        "sdk.qq": "import std/http\nmain() uint: 1\n",
        "multiline.qq": 'main(v uint[2], i,d uint) uint:\n message="é"\n result=v[\n  i\n ]\n'
                        ' if message.len>0: return result/d\n 0\n',
        "division.qq": "main(n,d uint) uint: n/d\n",
        "precondition.qq": "positive(n uint) uint req n>0: n\nmain(n uint) uint: positive(n)\n",
        "root.qq": "import limits\nmain(v uint[2], i uint) uint: v[i]+limits.read(v,i)\n",
        "limits.qq": "pub read(v uint[2], i uint) uint: v[i]\n",
        "assumed.qq": "extern input(n uint) uint ens ret >= n\nmain() uint: 1\n",
        "opaque.qq": "extern struct SampleRecord\nmain() uint: 1\n",
        "generic.qq": "emit<T>(x T) T:\n asm_u32(0xd503201f)\n x\n"
                      "_unused<T>(x T) T:\n asm_u32(0xd503201f)\n x\n",
        "app.qq": "import helper\nmain() uint: helper.value()\n",
        "helper.qq": "extern optional() uint\nvalue() uint:\n trust { 1 }\n",
    }.items():
        (root / file).write_text(source, encoding="utf-8")


def check(compiler, std, root, baseline):
    settings = dict(os.environ, QQ_STD=str(std), QQ_NO_CACHE="1")

    def invoke(*args, status, command="safety"):
        result = subprocess.run([compiler, command, *args], capture_output=True,
                                text=True, cwd=root, env=settings, timeout=25)
        assert result.returncode == status and not result.stderr, (compiler, args, result)
        return result.stdout

    def report(file, *flags, status=0):
        result = json.loads(invoke(file, "--json", *flags, status=status))
        assert result["ok"] is (status == 0), result
        return result

    def locations(file, report, want):
        rows = report["root_unresolved_locations"]
        if len(rows) != len(want) or report["root_unresolved_obligations"] != len(want):
            raise AssertionError(report)
        source = (root / file).read_bytes()
        for row, (kind, prefix, text) in zip(rows, want):
            at = source.index(prefix + text) + len(prefix)
            expected = {"kind": kind, "file": file, "line": 1 + source.count(b"\n", 0, at),
                        "column": at - source.rfind(b"\n", 0, at), "span": [at, at + len(text)]}
            if row != expected:
                raise AssertionError((row, expected))

    prove = "--require-proved"
    extern = "--deny-extern"
    trust = "--max-trust"
    if baseline:
        assert report("unknown.qq")["root_unresolved_obligations"] == 1
        for flags in ((prove,), (extern,), (trust, "0")):
            result = report("unknown.qq", *flags, status=2)
            assert "unknown flag" in result["errors"][0]["msg"], result
        return

    usage = invoke("--help", status=0)
    assert all(flag in usage for flag in (prove, extern, trust)), usage
    assert "reported obligations that are unknown or assumed" in usage, usage
    assert "rejects extern functions, including unused declarations" in usage, usage
    clean = report("proved.qq")
    assert clean["proved"] == 1 and "policy_failures" not in clean, clean
    locations("proved.qq", clean, [])
    passed = report("proved.qq", prove, extern, trust, "0")
    assert passed.pop("policy_failures") == [] and passed == clean, passed

    unknown = report("unknown.qq")
    assert unknown["root_unresolved_obligations"] == 1 and "policy_failures" not in unknown, unknown
    locations("unknown.qq", unknown, [("bounds", b"v[", b"i")])
    locations("division.qq", report("division.qq"), [("div", b"n/", b"d")])
    locations("precondition.qq", report("precondition.qq"), [("req", b": ", b"positive(n)")])
    locations("multiline.qq", report("multiline.qq"),
              [("bounds", b"[\n  ", b"i"), ("div", b"result/", b"d")])
    mixed = report("root.qq")
    if mixed["dependency_unresolved_obligations"] != 1:
        raise AssertionError(mixed)
    locations("root.qq", mixed, [("bounds", b"v[", b"i")])
    failed = report("unknown.qq", prove, status=1)
    assert failed["policy_failures"] == [prove], failed
    assert report("unknown.qq", extern, trust, "0")["policy_failures"] == []
    assert f"policy {prove} failed" in invoke("unknown.qq", prove, status=1)

    sdk = report("sdk.qq", prove, status=1)
    assert sdk["root_unresolved_obligations"] == 0 and sdk["std_unresolved_obligations"] > 0, sdk
    assert sdk["policy_failures"] == [prove], sdk
    locations("sdk.qq", sdk, [])
    assumed = report("assumed.qq", prove, status=1)
    assert assumed["assumed"] == 1 and assumed["unresolved_obligations"] == 0, assumed
    assert assumed["policy_failures"] == [prove], assumed
    assert report("assumed.qq", prove, extern, status=1)["policy_failures"] == [prove, extern]
    opaque = report("opaque.qq", extern)
    assert opaque["extern"] == 0 and opaque["policy_failures"] == [], opaque

    # The public template has no instance. Its MMIO site is independent of the trust block limit.
    generic = report("generic.qq", trust, "0")
    site = {"fn": "generic.emit", "file": "generic.qq", "line": 1, "trust_blocks": 0, "trust_arena": 0,
            "uses_mem": False, "uses_mmio": True, "is_std": False}
    if generic["reachable_trust_count"] != 1 or generic["reachable_trust_sites"] != [site]:
        raise AssertionError(generic)

    deps = report("app.qq", extern, trust, "0", status=1)
    assert deps["root_extern"] == deps["root_unsafe_blocks"] == deps["reachable_extern_count"] == 0, deps
    assert deps["extern"] == deps["unsafe_blocks"] == 1, deps
    assert deps["policy_failures"] == [extern, trust], deps
    assert report("app.qq", trust, "1")["policy_failures"] == []
    assert report("app.qq", trust, str(2**64 - 1))["policy_failures"] == []

    disproved = report("disproved.qq", extern, status=1)
    assert disproved["disproved"] == 1 and disproved["policy_failures"] == [], disproved
    unchecked = report("unchecked.qq", prove, extern, status=1)
    assert unchecked["policy_failures"] is None and unchecked["errors"], unchecked
    if unchecked["root_unresolved_locations"] is not None:
        raise AssertionError(unchecked)

    for options in ((trust,), (trust, "--json"), (trust, "-1"), (trust, str(2**64)),
                    (trust, ""), (trust, "1", trust, "2")):
        # A following flag must survive error handling, even where the count is missing.
        trailing = () if "--json" in options else ("--json",)
        result = json.loads(invoke("proved.qq", *options, *trailing, status=2))
        assert result["ok"] is False and trust in result["errors"][0]["msg"], result
    cost = json.loads(invoke("proved.qq", "--json", prove, status=2, command="cost"))
    assert prove in cost["errors"][0]["msg"], cost


if __name__ == "__main__":
    if not __debug__:
        raise SystemExit("Safety policy checks require Python assertions")
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    parser.add_argument("--qqc", type=Path)
    parser.add_argument("--std", type=Path, required=True)
    parser.add_argument("--baseline", action="store_true")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq-safety-policy-") as temp:
        root = Path(temp)
        fixtures(root)
        for tool in (args.qq, args.qqc):
            if tool is not None:
                check(tool.resolve(), args.std.resolve(), root, args.baseline)
    print("Installed compiler accepts unknown obligations and rejects policy flags"
          if args.baseline else "Safety policy checks passed")
