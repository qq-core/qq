#!/usr/bin/env python3
"""Check startup of verified web examples in the generated browser runtime."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner, unique_fields
from verify_receipts import build_probe
from verify_web_bundle import check_bundles

ROOT = Path(__file__).resolve().parents[1]

COUNTER_EXPORTS = """
rate(i uint) f64 uses panic:
 rates f64[2]=[64.0,128.0]
 rates[i]
update(dt f64) uses io alloc panic state: change((dt*rate(0)) as int)
"""

HOST = """
import nodeAssert from 'node:assert/strict';
import {createHash} from 'node:crypto';
import {readFileSync} from 'node:fs';
const wasm = readFileSync('app.wasm');
const fetch = async () => ({arrayBuffer: async () => wasm});
const logs = [], frames = [], ids = new Map();
console.log = (...args) => logs.push(args.join(' '));
let probes = 0;
const OffscreenCanvas = class { transferToImageBitmap() {} };
const navigator = {gpu: {requestAdapter() { probes++; return Promise.resolve(null); }}};
function element() {
    return {
        style: {}, appendChild() {},
        setAttribute(k, v) { if (k === 'id') ids.set(v, this); },
        addEventListener(k, f) { this[k] = f; },
        getContext(k) { if (k === '2d') return this; },
        putImageData(img, x, y) {
            nodeAssert.deepEqual([img.width, img.height, img.data.length, x, y], [320, 240, 320 * 240 * 4, 0, 0]);
            frames.push(createHash('sha256').update(img.data).digest('hex'));
        },
        clearRect() {}, fillRect() {}, fillText() {},
    };
}
const window = {};
const document = {body: element(), createElement: element, getElementById: k => ids.get(k)};
"""

COUNTER = """
nodeAssert.equal(probes, 0);
nodeAssert.deepEqual(frames, []);
nodeAssert.deepEqual(logs, ['Count: 0', 'Count: 1', 'Count: 2', 'Count: 1', 'Count: 0', 'WEB_COUNTER_OK']);
nodeAssert.equal(ids.get('count').textContent, 'Count: 0');
const api = instance.exports;
nodeAssert(!('change' in api));
nodeAssert.equal(api.update(1 / 64), undefined);
api.update(1 / 16);
nodeAssert.equal(ids.get('count').textContent, 'Count: 5');
nodeAssert.deepEqual(logs.slice(6), ['Count: 1', 'Count: 5']);
nodeAssert.equal(api.rate(1n), 128);
nodeAssert.throws(() => api.rate(2n), e => e.qqTrap === 5);
"""

UI = """
nodeAssert.equal(probes, 1);
nodeAssert.equal(logs.length, 1);
nodeAssert.equal(ids.get('status').textContent, logs[0]);
const summary = logs[0].match(/^WEB_UI_OK crc1=0x([0-9a-f]{8}) crc2=0x([0-9a-f]{8}) rects=(\\d+)$/);
nodeAssert(summary && summary[1] !== summary[2] && Number(summary[3]) > 21);
nodeAssert.equal(frames.length, 4);
nodeAssert.equal(frames[0], frames[1]);
nodeAssert.notEqual(frames[0], frames[3]);
"""


def observe(node, app, assertions, gpu):
    runtime = (app / "qq_web.js").read_text(encoding="utf-8")
    if ("web_gpu_present(" in runtime) != gpu:
        raise ValueError(f"{app.name} has unexpected GPU imports")
    script = (HOST + runtime + "\nconst {instance} = await ready;\n" + assertions
              + "process.stdout.write(JSON.stringify({logs, frames, probes}));\n")
    run = subprocess.run([node, "--input-type=module"], cwd=app, input=script, capture_output=True,
                         text=True, timeout=30)
    if run.returncode or run.stderr:
        raise ValueError(f"{app.name} startup failed: {run.stdout}\n{run.stderr}")
    return json.loads(run.stdout, object_pairs_hook=unique_fields)


def check_boot(qq, node="node"):
    settings = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_NO_CACHE="1")
    with tempfile.TemporaryDirectory(prefix="qq-verified-web-apps-") as temp:
        work = Path(temp)
        probe = build_probe(qq, ROOT, work, settings, direct=direct_runner("x86_64-linux", ROOT) == ())
        counter = work / "web_counter.qq"
        source = ROOT / "examples/web_counter.qq"
        counter.write_text(source.read_text(encoding="utf-8") + COUNTER_EXPORTS, encoding="utf-8")
        apps = ((counter, ("update", "rate"), COUNTER, False),
                (ROOT / "examples/web_ui.qq", (), UI, True))
        for source, exports, assertions, gpu in apps:
            previous = None
            for release in (False, True):
                profile = "release" if release else "dev"
                bundle = work / f"{source.stem}-{profile}"
                digest = check_bundles(qq, probe, source, bundle, bundle.with_name(bundle.name + "-plain"),
                                       settings, release, exports=exports)
                actual = (digest, observe(node, bundle, assertions, gpu))
                if previous is not None and actual != previous:
                    raise ValueError(f"{source.stem} source or startup observations changed between profiles")
                previous = actual
                print(f"PASS {bundle.name} verified startup")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--node", default="node")
    args = parser.parse_args()
    check_boot(args.qq.resolve(), args.node)


if __name__ == "__main__":
    main()
