"""Check TypeScript declarations generated for scalar Wasm exports."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess

if __package__:
    from .verify_receipts import unique_fields
    from .wasm_sections import name as section_name, sections
    from .wasm_test_support import require
else:
    from verify_receipts import unique_fields
    from wasm_sections import name as section_name, sections
    from wasm_test_support import require


DOC_SOURCE = """narrow(x word, y f64) f64: (x as f64) + y
wide_input(x word, y uint) word: x + (y as word)
wide_result(x word) int: x as int
main() {}
"""


def signature(export):
    params = []
    for index, parameter in enumerate(export["params"]):
        kind = parameter["type"]["js"]
        if kind == "bigint":
            kind = "bigint | number"
        params.append(f"a{index}: {kind}")
    result = export["result"]["js"]
    if result == "undefined":
        result = "void"
    return f'{json.dumps(export["name"])}: ({", ".join(params)}) => {result};'


def check_binding_docs(wasm: Path, inputs: bool, results: bool):
    data = wasm.with_suffix(".d.mts").read_bytes()
    require(data == wasm.with_suffix(".d.ts").read_bytes(), (wasm, "TypeScript declarations differ"))
    text = data.decode()
    marker = "export interface QqExports {"
    header, interface, tail = text.partition(f"\n */\n{marker}\n")
    body, end, _ = tail.partition("\n}\n")
    require(interface and end and text.splitlines().count(marker) == 1,
            (wasm, "expected one QqExports interface"))
    require(header.startswith("/**\n") and "*/" not in header, (wasm, "expected a binding comment"))
    require("Initialize the instance before binding." in header, (wasm, header))
    require(("safe integer Numbers" in header) == inputs, (wasm, header))
    require(("use BigInt" in header) == results, (wasm, header))

    module = wasm.read_bytes()
    embedded = []
    for section, start, stop in sections(module):
        if section == 0:
            name, pos = section_name(module, start, stop)
            if name == "qq.abi":
                embedded.append(module[pos:stop])
    abi = wasm.with_suffix(".abi.json").read_bytes()
    require(embedded == [abi], (wasm, "expected one matching qq.abi section"))
    manifest = json.loads(abi, object_pairs_hook=unique_fields)
    expected = [signature(export) for export in manifest["exports"]]
    actual = [line.strip() for line in body.splitlines()]
    require(expected and actual == expected, (wasm, "QqExports differs from the ABI", actual, expected))


def typescript_check(wasm: Path, tsc: Path):
    consumer = wasm.parent / "consumer.mts"
    consumer.write_text("""import { bindExports } from BINDINGS;
declare const instance: WebAssembly.Instance;
const api = bindExports(instance);
const wide: bigint = api.as_wide(9007199254740993n);
const safe: bigint = api.as_wide(Number.MAX_SAFE_INTEGER);
// @ts-expect-error uint parameters reject strings
api.as_wide('1');
// @ts-expect-error generated declarations reject missing exports
api.missing_export();
""".replace("BINDINGS", json.dumps("./" + wasm.with_suffix(".mjs").name)))
    for resolution, module in (("NodeNext", "NodeNext"), ("Bundler", "ESNext")):
        subprocess.run([str(tsc), "--strict", "--noEmit", "--target", "ES2022",
                        "--module", module, "--moduleResolution", resolution,
                        "--lib", "ES2022,DOM", str(consumer)],
                       cwd=wasm.parent, check=True, timeout=30)
        print(resolution, "strict TypeScript bindings passed")
