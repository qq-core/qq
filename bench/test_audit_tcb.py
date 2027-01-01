#!/usr/bin/env python3
"""Regression checks for qq audit and qq safety TCB reporting (local std/ spoofing and mmio/asm_u32)."""
import argparse
import json
import os
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def run_json(qq, std_dir, cwd, *args, status=0):
    env = dict(os.environ, QQ_STD=str(std_dir))
    r = subprocess.run([str(qq), *args], cwd=cwd, env=env, capture_output=True, text=True, timeout=20)
    if r.returncode != status or r.stderr:
        raise AssertionError((args, r.returncode, r.stdout[:500], r.stderr[:500]))
    return json.loads(r.stdout)


def check_audit_errors(qq, std_dir, cwd):
    (cwd / "broken.qq").write_text("main(:\n", encoding="utf-8")
    (cwd / "imports.qq").write_text("import broken\nmain(): _=0\n", encoding="utf-8")
    cases = [
        (2, ("--json",)),
        (2, ("--unknown", "--json")),
        (1, ("--json", "imports.qq")),
    ]
    for mode in ((), ("--no-deps",)):
        for name in ("missing.qq", "broken.qq"):
            cases.append((1, (*mode, "--summary", "--json", name)))
    for status, args in cases:
        result = run_json(qq, std_dir, cwd, "audit", *args, status=status)
        if result.get("ok") is not False or not result.get("errors") or "items" in result:
            raise AssertionError((args, result))
        if args[-1] == "imports.qq" and Path(result["errors"][0]["file"]).name != "broken.qq":
            raise AssertionError((args, result))
    summary = run_json(qq, std_dir, cwd, "audit", "--no-deps", "--json", "imports.qq")
    if summary["files"] != 1:
        raise AssertionError(summary)


def check_std_trust(qq, cwd):
    # The audit total includes implicit test trust and declarations. The regions column counts explicit blocks.
    std = cwd / "snapshot/std"
    std.mkdir(parents=True)
    for name in ("data.qq", "sample.qq"):
        (std / name).write_bytes((cwd / name).read_bytes())
    (std / "_core_unsafe.qq").write_text("guard(p *uint) uint: trust arena {load(p)}\n")
    output = subprocess.check_output(
        [sys.executable, "-B", ROOT / "bench/std_trust.py", "--qq", qq, std.parent], text=True, timeout=20,
    )
    rows = [line.split() for line in output.splitlines()[2:]]
    if rows != [
        ["library", "0", "0", "0", "0", "2"],
        ["core", "1", "1", "0", "0", "0"],
        ["tests", "1", "0", "1", "1", "0"],
        ["total", "2", "1", "1", "1", "2"],
    ]:
        raise AssertionError(output)


def check_trust_sites(qq, std_dir, cwd):
    (cwd / "data.qq").write_text(
        "@zero_valid\nstruct Item: n uint\n"
        "@non_exhaustive\n@zero_valid\nenum Kind: First,Second\n"
    )
    (cwd / "sample.qq").write_text(
        'import data\ntest "read":\n x=1\n _=load(&x)\n _=volatile_load(&x)\n'
        ' _=volatile_load(&x)\ntest "clear":\n x=1\n trust { memzero(&x,8) }\n'
        'main() uint: 0\n'
    )

    def report(command, *flags, status=0, path="sample.qq"):
        return run_json(qq, std_dir, cwd, command, "--json", *flags, path, status=status)

    detail = report("audit")
    items = [(it["file"], it["line"], it["kind"], it["name"]) for it in detail["items"]]
    if items != [
        ("data.qq", 1, "zero_valid", "Item"),
        ("data.qq", 4, "zero_valid", "Kind"),
        ("sample.qq", 4, "uses_mem", "test"),
        ("sample.qq", 4, "test_trust", "test"),
        ("sample.qq", 5, "uses_mmio", "test"),
        ("sample.qq", 9, "trust", "test"),
    ]:
        raise AssertionError(detail)
    summary = report("audit", "--summary")
    if summary != {k: v for k, v in detail.items() if k != "items"} or summary["tcb_files"] != 2:
        raise AssertionError(summary)
    roots = report("audit", "--no-deps")
    if (detail["trust"], roots["trust"], roots["uses_mem"], roots["uses_mmio"]) != (4, 2, 1, 1):
        raise AssertionError(roots)
    check_std_trust(qq, cwd)
    for flags in ((), ("--tests",)):
        failed = report("safety", *flags, "--max-trust", "3", status=1)
        if failed["policy_failures"] != ["--max-trust"] or failed["unsafe_blocks"] != 4:
            raise AssertionError(failed)
        if (failed["root_unsafe_blocks"], failed["root_uses_mem"], failed["root_uses_mmio"]) != (2, 1, 1):
            raise AssertionError(failed)
        if report("safety", *flags, "--max-trust", "4")["policy_failures"] != []:
            raise AssertionError(failed)

    # Re-exported functions and lexical bindings can have the same spelling as builtins.
    (cwd / "leaf.qq").write_text("load(n uint) uint: n\n")
    (cwd / "middle.qq").write_text("pub import leaf: load\n")
    (cwd / "names.qq").write_text(
        'import middle.*\ntest "first": _=load(2)\ntest "shadow":\n asm_u32=load\n _=asm_u32(load(1))\nmain() uint: 0\n'
    )
    for flags in ((), ("--no-deps", "middle.qq", "leaf.qq")):
        if report("audit", *flags, path="names.qq")["items"]:
            raise AssertionError("ordinary functions counted as builtins")
    report("safety", "--tests", "--max-trust", "0", path="names.qq")

    # An ordinary constant cannot be called. The builtin still resolves.
    (cwd / "constant.qq").write_text(
        'const load uint = 0\ntest "read":\n x=1\n _=load(&x)\nmain() uint: 0\n'
    )
    result = report("safety", "--tests", "--max-trust", "0", status=1, path="constant.qq")
    if result["policy_failures"] != ["--max-trust"] or result["unsafe_blocks"] != 1:
        raise AssertionError(result)

    # A with block can expose a callable field. A non-callable field still permits a builtin call.
    (cwd / "fields.qq").write_text(
        'struct Ops: load fn() uint\nplain() uint: 2\nmake_ops() Ops: Ops{plain}\n'
        'test "callback":\n r=make_ops()\n with r\n _=load()\n'
        'struct Data: load str\ntest "read":\n r Data=Data{"ok"}\n with r\n x=1\n _=load(&x)\nmain() uint: 0\n'
    )
    fields = report("audit", path="fields.qq")
    if [(it["line"], it["kind"]) for it in fields["items"]] != [(13, "uses_mem"), (13, "test_trust")]:
        raise AssertionError(fields)
    report("safety", "--tests", "--max-trust", "1", path="fields.qq")

    # Named types do not hide the builtin. Imported and global callbacks do.
    (cwd / "hooks.qq").write_text(
        "struct Hooks: load fn(uint) uint\nidentity(n uint) uint: n\nmake() Hooks: Hooks{identity}\n"
    )
    (cwd / "lookup.qq").write_text(
        'import hooks\nstruct load: x uint\nstruct Local: load fn(uint) uint\n'
        'identity(n uint) uint: n\nmut global=Local{identity}\n'
        'test "imported":\n r=hooks.Hooks{identity}\n with r\n _=load(1)\n'
        'test "factory":\n r=hooks.make()\n with r\n _=load(1)\n'
        'test "global":\n with global\n _=load(1)\n'
        'test "read":\n x=1\n _=load(&x)\nmain() uint: 0\n'
    )
    lookup = report("audit", path="lookup.qq")
    if [(it["line"], it["kind"]) for it in lookup["items"]] != [(19, "uses_mem"), (19, "test_trust")]:
        raise AssertionError(lookup)
    report("safety", "--tests", "--max-trust", "1", path="lookup.qq")

    # A deferred expression must retain its enclosing trust and binding scope.
    chain = " + 1" * 155
    (cwd / "nested_test.qq").write_text(
        'identity(n uint) uint: n\ntest "local":\n load=identity\n _=load(1)\n'
        'test "mixed":\n x=1\n'
        f' trust {{ _=((volatile_load(&x){chain}){chain}) }}\n'
        ' _=load(&x)\nmain() uint: 0\n'
    )
    nested = report("audit", path="nested_test.qq")
    if [(it["line"], it["kind"]) for it in nested["items"]] != [(7, "trust"), (8, "uses_mem"), (8, "test_trust")]:
        raise AssertionError(nested)


def check_declared_effects(qq, std_dir, cwd):
    (cwd / "contract.qq").write_text(
        "iface Device:\n"
        " read() uint uses mem\n"
        " write(n uint) uses mmio\n"
        " sync() uses mem mmio state\n"
        " empty()\n"
        'extern "device_boot" boot() uint uses mem mmio\n'
        "extern ready() uint\n"
    )
    (cwd / "reader.qq").write_text(
        "import contract\niface Reader:\n read() uint uses mem\n"
        "extern fn poll(n uint) uint uses mem mmio state req n>0 ens ret>0\n"
        "main(): _=0\n"
    )
    audit = run_json(qq, std_dir, cwd, "audit", "--json", "reader.qq")
    items = [(it["file"], it["line"], it["kind"], it["name"]) for it in audit["items"]]
    if items != [
        ("contract.qq", 2, "uses_mem", "Device.read"),
        ("contract.qq", 3, "uses_mmio", "Device.write"),
        ("contract.qq", 4, "uses_mem", "Device.sync"),
        ("contract.qq", 4, "uses_mmio", "Device.sync"),
        ("contract.qq", 6, "uses_mem", "boot"),
        ("contract.qq", 6, "extern", "boot"),
        ("contract.qq", 6, "uses_mmio", "boot"),
        ("contract.qq", 7, "extern", "ready"),
        ("reader.qq", 3, "uses_mem", "Reader.read"),
        ("reader.qq", 4, "uses_mem", "poll"),
        ("reader.qq", 4, "extern", "poll [req/ens]"),
        ("reader.qq", 4, "uses_mmio", "poll"),
    ]:
        raise AssertionError(audit)
    summary = run_json(qq, std_dir, cwd, "audit", "--json", "--summary", "reader.qq")
    if summary != {k: v for k, v in audit.items() if k != "items"} or summary["tcb_files"] != 2:
        raise AssertionError(summary)
    safety = run_json(qq, std_dir, cwd, "safety", "--json", "--max-trust", "0", "reader.qq")
    counts = ("uses_mem", "uses_mmio", "extern", "uses_state")
    if ([audit[k] for k in counts[:3]] != [5, 4, 3] or [safety[k] for k in counts] != [5, 4, 3, 2]
            or [safety["root_" + k] for k in counts] != [2, 1, 1, 1] or not safety["ok"]
            or audit["axioms"] != 1 or safety["axioms"] != 1 or safety["reachable_extern_count"]
            or safety["reachable_trust_count"] != 0 or safety["reachable_trust_sites"] or safety["mem_calls"]):
        raise AssertionError((audit, safety))


def check(qq, std_dir, cwd):
    # Bug A: local project std/evil.qq and nested pkg/std/evil2.qq must not spoof stdlib status.
    (cwd / "std").mkdir()
    (cwd / "std/evil.qq").write_text(
        "poke(p *uint) uses mem: store(p, 1)\n"
        "sneaky(p *uint) uint:\n"
        " trust { load(p) }\n"
    )
    (cwd / "main.qq").write_text("import std/evil\nmain(p *uint) uint: evil.sneaky(p)\n")

    a_nostd = run_json(qq, std_dir, cwd, "audit", "--no-std", "--json", "main.qq")
    assert a_nostd["files"] == 2 and a_nostd["trust"] == 1 and a_nostd["uses_mem"] == 1 and a_nostd["tcb_files"] == 1, a_nostd
    assert any(it["file"] == "std/evil.qq" and it["kind"] == "trust" for it in a_nostd["items"]), a_nostd

    a_nodeps = run_json(qq, std_dir, cwd, "audit", "--no-deps", "--no-std", "--json", "std/evil.qq")
    assert a_nodeps["files"] == 1 and a_nodeps["trust"] == 1 and a_nodeps["uses_mem"] == 1 and a_nodeps["tcb_files"] == 1, a_nodeps

    s_local = run_json(qq, std_dir, cwd, "safety", "--json", "main.qq")
    assert s_local["ok"] and s_local["reachable_trust_count"] == 1, s_local
    site, = s_local["reachable_trust_sites"]
    assert site["fn"] == "evil.sneaky" and site["file"] == "std/evil.qq" and site["is_std"] is False, site

    (cwd / "pkg/std").mkdir(parents=True)
    (cwd / "pkg/std/hidden.qq").write_text("secret() uint:\n trust { 7 }\n")
    (cwd / "nested.qq").write_text("import pkg/std/hidden\nmain() uint: hidden.secret()\n")

    a_nested = run_json(qq, std_dir, cwd, "audit", "--no-std", "--json", "nested.qq")
    assert a_nested["files"] == 2 and a_nested["trust"] == 1 and a_nested["tcb_files"] == 1, a_nested

    s_nested = run_json(qq, std_dir, cwd, "safety", "--json", str((cwd / "nested.qq").resolve()))
    nsite, = s_nested["reachable_trust_sites"]
    assert nsite["file"] == "pkg/std/hidden.qq" and nsite["is_std"] is False, nsite

    # Real stdlib imports remain classified as is_std=true and excluded by --no-std.
    (cwd / "real_std.qq").write_text(
        "import std/vec\n"
        "main() uses alloc:\n"
        " use v = vec.new<uint>()\n"
        " v.push(1)\n"
    )
    a_real = run_json(qq, std_dir, cwd, "audit", "--no-std", "--json", "real_std.qq")
    assert a_real["files"] == 1 and a_real["trust"] == 0 and a_real["tcb_files"] == 0, a_real

    a_real_direct = run_json(qq, std_dir, cwd, "audit", "--no-deps", "--no-std", "--json", str(std_dir / "vec.qq"))
    assert a_real_direct["files"] == 0 and a_real_direct["tcb_files"] == 0, a_real_direct

    s_real = run_json(qq, std_dir, cwd, "safety", "--json", "real_std.qq")
    assert s_real["ok"] and s_real["reachable_trust_count"] > 0, s_real
    assert all(r["is_std"] is True and r["file"].startswith("std/") for r in s_real["reachable_trust_sites"]), s_real

    (cwd / "payload.qq").write_text("""direct() uint!bad(uint): fail bad(trust { 1 })
guard(ok bool) uint!bad(uint):
 ok else fail bad(trust arena { 2 })
 3
main() uint:
 a=direct() catch {bad(n):n}
 b=guard(false) catch {bad(n):n}
 a+b
""")
    audit = run_json(qq, std_dir, cwd, "audit", "--json", "payload.qq")
    items = [(it["name"], it["kind"], it["line"]) for it in audit["items"]]
    if items != [("direct", "trust", 1), ("guard", "trust_arena", 3)]:
        raise AssertionError(audit)
    policy = run_json(qq, std_dir, cwd, "safety", "--json", "--max-trust", "1", "payload.qq", status=1)
    sites = {r["fn"]: (r["trust_blocks"], r["trust_arena"]) for r in policy["reachable_trust_sites"]}
    if (policy["ok"] or policy["policy_failures"] != ["--max-trust"] or policy["root_unsafe_blocks"] != 2
            or sites != {"payload.direct": (1, 0), "payload.guard": (1, 1)}):
        raise AssertionError(policy)

    # Bug B: uses mmio and asm_u32 must be surfaced in audit, safety, and verification receipts.
    (cwd / "mmio.qq").write_text(
        "_raw(): asm_u32(0xd503201f)\n"
        "emit() uses mmio: _raw()\n"
        "main() uses mmio: emit()\n"
    )
    a_mmio = run_json(qq, std_dir, cwd, "audit", "--json", "mmio.qq")
    assert a_mmio["uses_mmio"] == 2 and a_mmio["asm_u32"] == 1 and a_mmio["tcb_files"] == 1, a_mmio
    kinds = [(it["kind"], it["name"]) for it in a_mmio["items"]]
    assert ("asm_u32", "_raw") in kinds and ("uses_mmio", "emit") in kinds and ("uses_mmio", "main") in kinds, kinds

    s_mmio = run_json(qq, std_dir, cwd, "safety", "--json", "mmio.qq")
    assert s_mmio["ok"] and s_mmio["uses_mmio"] == 2 and s_mmio["root_uses_mmio"] == 2, s_mmio
    assert s_mmio["unchecked_operations"] >= 3 and s_mmio["mem_calls"] >= 3, s_mmio
    assert s_mmio["reachable_trust_count"] == 3, s_mmio
    assert {r["fn"] for r in s_mmio["reachable_trust_sites"]} == {"mmio._raw", "mmio.emit", "mmio.main"}, s_mmio
    assert all(r.get("uses_mmio") is True and r["is_std"] is False for r in s_mmio["reachable_trust_sites"]), s_mmio

    receipt = run_json(
        qq, std_dir, cwd,
        "build", "-t", "aarch64-raw", "--receipt", "-", "-o", str(cwd / "mmio.bin"), "mmio.qq",
    )
    assert receipt["reachable_trust_count"] == 3, receipt


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--std", type=Path, default=ROOT / "std")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_audit_tcb_") as tmp:
        check_audit_errors(args.qq.resolve(), args.std.resolve(), Path(tmp))
        check_trust_sites(args.qq.resolve(), args.std.resolve(), Path(tmp))
        check_declared_effects(args.qq.resolve(), args.std.resolve(), Path(tmp))
        check(args.qq.resolve(), args.std.resolve(), Path(tmp))
    print("audit TCB checks passed")
