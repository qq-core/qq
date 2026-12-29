"""Check that MIR selection preserves Wasm public wrappers and trap order."""
import json
import re
import subprocess

from direct_host import unique_fields
from test_shared_mir import run
from verify_receipts import check_receipt_schema
from wasm_parity import HOST, quoted, run_wast
from wasm_sections import export_kinds, imports, name, receipt_counts, sections

SOURCE = """pub divide(a,d uint,enabled bool) uint:
 if enabled: return a/d
 a

pub guarded(d byte) uint req d>0:
 100/(d as uint)

pub low_word(a uint,b byte) word:
 (a^(b as uint)) as word

main() {}
"""


def scalar_type(qq, wasm, js):
    return {"qq": qq, "wasm": wasm, "js": js}


def signature(name, result, **params):
    return {"name": name, "params": [{"name": key, "type": ty} for key, ty in params.items()], "result": result}


U64 = scalar_type("u64", "i64", "bigint")
BYTE = scalar_type("u8", "i32", "number")
BOOL = scalar_type("bool", "i32", "boolean")
WORD = scalar_type("u32", "i32", "number")
ABI = {
    "schema": 1, "target": "wasm32", "memory": "memory", "initialize": None,
    "exports": [signature("divide", U64, a=U64, d=U64, enabled=BOOL),
                signature("guarded", U64, d=BYTE), signature("low_word", WORD, a=U64, b=BYTE)],
}
EXPORTS = tuple(item["name"] for item in ABI["exports"])
CASES = (
    ("divide", (("i64", -1), ("i64", 7), ("i32", -2147483648)), "i64", ((1 << 64) - 1) // 7, 0),
    ("divide", (("i64", -1), ("i64", 0), ("i32", 0)), "i64", -1, 0),
    ("divide", (("i64", 37), ("i64", 0), ("i32", 2)), "i64", 0, 16),
    ("guarded", (("i32", 258),), "i64", 50, 0),
    ("guarded", (("i32", 256),), "i64", 0, 2),
    ("low_word", (("i64", 2147483649), ("i32", 257)), "i32", -2147483648, 0),
)
INVOKE_WARNING = re.compile(rb"^warning: using `--invoke` with a function .*\n", re.M)


def abi_section(image):
    matches = []
    for section, start, end in sections(image):
        if section == 0:
            field, payload = name(image, start, end)
            if field == "qq.abi":
                matches.append(image[payload:end])
    if len(matches) != 1:
        raise ValueError(f"expected one Wasm export ABI section, got {len(matches)}")
    return matches[0]


def check_abi(sidecar, *images):
    if any(abi_section(image) != sidecar for image in images):
        raise ValueError("Wasm embedded ABI differs from the sidecar")
    manifest = json.loads(sidecar, object_pairs_hook=unique_fields)
    if manifest != ABI or type(manifest["schema"]) is not int:
        raise ValueError("Wasm export ABI differs from the fixture")
    for image in images:
        kinds = export_kinds(image)
        if kinds.get(manifest["memory"]) != 2:
            raise ValueError("Wasm export ABI requires a memory export")
        if any(kinds.get(item["name"]) != 0 for item in manifest["exports"]):
            raise ValueError("Wasm export ABI requires function exports")


def execute(path, target, wasmtime):
    if target == "wasm32-wasi":
        for fn, args, _, result, trap in CASES:
            p = subprocess.run([wasmtime, "run", "--invoke", fn, path, *(str(value) for _, value in args)],
                               capture_output=True, timeout=15)
            stdout = b"" if trap else f"{result}\n".encode()
            stderr = f"qq trap 0x{trap:08x}\n".encode() if trap else b""
            if (p.returncode, p.stdout, INVOKE_WARNING.sub(b"", p.stderr)) != (int(bool(trap)), stdout, stderr):
                raise ValueError(f"{path} {fn}{args} expected {stdout!r} {stderr!r}, got {p}")
        return
    data = quoted(path.read_bytes())
    lines = [HOST, f"(module definition $code binary {data})"]
    for i, (fn, args, ty, result, trap) in enumerate(CASES):
        guest = f"$api{i}"
        lines += ['(invoke $host "reset" (i32.const 0))', f"(module instance {guest} $code)"]
        values = " ".join(f"({w}.const {v})" for w, v in args)
        call = f'(invoke {guest} "{fn}" {values})'
        lines.append(f'(assert_trap {call} "unreachable")' if trap else
                     f"(assert_return {call} ({ty}.const {result}))")
        lines.append(f'(assert_return (invoke $host "state") (i32.const 0) '
                     f"(i32.const {trap}) (i32.const {int(bool(trap))}))")
    run_wast(wasmtime, path.with_suffix(".wast"), lines, len(CASES))


def check(tmp, qq, driver, verify, wasmtime):
    fixture = tmp / "export-abi.qq"
    fixture.write_text(SOURCE)
    flags = [arg for fn in EXPORTS for arg in ("--export", fn)]
    for mode, target, namespace in (("wasm", "wasm32", "env"), ("wasi", "wasm32-wasi", "wasi_snapshot_preview1")):
        cli, ordinary, mir = (tmp / f"exports-{mode}-{kind}.wasm" for kind in ("cli", "ordinary", "mir"))
        receipt = run(qq, "build", "--release", "--verify-output", "--receipt", "-", "-t", target,
                      *flags, "-o", cli, fixture)
        check_receipt_schema(json.loads(receipt), cli, target, True)
        direct_count = run(driver, fixture, mode, "direct", ordinary, *EXPORTS)
        mir_count = run(driver, fixture, mode, "mir", mir, *EXPORTS)
        if (direct_count, mir_count) != ("0\n", "1\n"):
            raise ValueError(f"{target} expected one selected body, got {direct_count!r} {mir_count!r}")
        before, after = ordinary.read_bytes(), mir.read_bytes()
        if cli.read_bytes() != before or before == after or len(after) > len(before):
            raise ValueError(f"{target} expected a distinct MIR image no larger than verified ordinary emission")
        if imports(before, namespace) != imports(after, namespace):
            raise ValueError(f"{target} MIR changed the imports")
        abi = cli.with_suffix(".abi.json").read_bytes()
        check_abi(abi, before, after)
        verify(target, mir, receipt_counts(after)[0])
        for p in (ordinary, mir):
            execute(p, target, wasmtime)
        print(f"{target} verified public exports and passed {2*len(CASES)} host calls", flush=True)
