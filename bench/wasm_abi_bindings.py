"""Check TypeScript declarations generated for scalar Wasm exports."""
from __future__ import annotations

import json
from pathlib import Path
import subprocess


DOC_SOURCE = """narrow(x word, y f64) f64: (x as f64) + y
wide_input(x word, y uint) word: x + (y as word)
wide_result(x word) int: x as int
main() {}
"""


def check_binding_docs(wasm: Path, inputs: bool, results: bool):
    text = wasm.with_suffix(".d.mts").read_text()
    assert text == wasm.with_suffix(".d.ts").read_text(), wasm
    header = text.split("export interface QqExports", 1)[0]
    assert "Initialize the instance before binding." in header, (wasm, header)
    assert ("safe integer Numbers" in header) == inputs, (wasm, header)
    assert ("use BigInt" in header) == results, (wasm, header)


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
