#!/usr/bin/env python3
"""Replay the same gestures on Canvas2D and WebGPU in the Node runner."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from test_verify_web_apps import check_boot

ROOT = Path(__file__).resolve().parents[1]


def check_output(qq: Path, release: bool) -> None:
    # Write past a pipe buffer, reuse the storage and mix raw writes with lines.
    source = r"""import std/io
import std/os
import std/str
main() uses io alloc mem:
 // The Node runners reuse guest storage across lookups of different names.
 assert(os.env("toString")==none)
 assert((os.env("constructor") ?? "")=="own")
 plain=os.env("QQ_INPUT_TEXT") ?? ""
 empty=os.env("QQ_INPUT_EMPTY") ?? "missing"
 assert((os.env("\xef\xbb\xbfQQ_INPUT_TEXT") ?? "") == "leading")
 assert(plain=="plain"&&empty=="")
 assert(plain.ptr==(os.env("QQ_INPUT_TEXT") ?? "").ptr)
 assert(empty.ptr==(os.env("QQ_INPUT_EMPTY") ?? "missing").ptr)
 b=str.repeat("a",131072)
 io.print(b.as_str())
 for i..b.len: b[i]='b'
 io.println("\xff\x00")
 io.println("")
 io.eprint(b.as_str())
 io.eprintln("\xef\xbb\xbfΩ🦊")
 finish()?
finish()!overflow: fail overflow
"""
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "output.qq"
        app.write_text(source, encoding="utf-8")
        for target in ("wasm32", "web"):
            cmd = [qq, "run", "-t", target, *(["--release"] if release else []), app]
            env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_INPUT_TEXT="plain", QQ_INPUT_EMPTY="")
            env.pop("TOSTRING" if os.name == "nt" else "toString", None)
            env["constructor"] = "own"
            env["\ufeffQQ_INPUT_TEXT"] = "leading"
            p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, timeout=30)
            if p.returncode != 1 or p.stdout != b"a" * 131072 + b"\xff\0\n\n":
                raise ValueError(f"{cmd!r} produced {len(p.stdout)} stdout bytes and exit {p.returncode}")
            if p.stderr != b"b" * 131072 + "\ufeffΩ🦊\nqq error: overflow\n".encode():
                raise ValueError(f"{cmd!r} produced unexpected stderr of {len(p.stderr)} bytes")


def check_input(qq: Path, release: bool) -> None:
    source = """import std/web
show(s str) uses io: web.log(s)
raw(s str) uses io: print_u(s.len as uint)
main() uses io:
 assert(946684800000 <= sys_unix_ms() < 4102444800000)
 e=web.node(web.body(),"input","q")
 web.on_text(e,show)
 web.on_input(e,raw)
 web.on_text(e,|s| web.log(s))
"""
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "input.qq"
        app.write_text(source)
        cmd = [qq, "run", "-t", "web", *(["--release"] if release else []), app]
        env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_WEB_EVENTS="input:#q=AΩ🦊;input:#q=")
        p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
        expected = ["AΩ🦊", "7", "AΩ🦊", "", "0", ""]
        if p.returncode or p.stdout.splitlines() != expected:
            raise ValueError(f"unexpected web text input results: {p.stdout!r} {p.stderr!r}")
        if not release:
            # The browser bindings use different host APIs from the Node runner.
            subprocess.run([qq, "build", "-t", "web", "-o", tmp, app], cwd=ROOT, env=env, check=True, timeout=30)
            js = (Path(tmp) / "qq_web.js").read_text() + """
import assert from "node:assert/strict";
let crypto, Date;
const mem = new WebAssembly.Memory({initial: 1});
const {env} = createWebImports({}, {mem});
let input, next = 16;
const seen = [], live = [];
const body = {addEventListener(type, cb) {
    assert.equal(type, "input");
    input = value => cb({target: {value}});
}};
const bridge = createWebImports({body}, {mem, exports: {
    qq_alloc(n) {
        const p = next;
        next += n;
        if (next > mem.buffer.byteLength) mem.grow(Math.ceil(n / 65536));
        live.push(p);
        if (seen.length === 1 && live.length === 1) { input("nested"); mem.grow(1); }
        return p;
    },
    qq_free(p) { assert.equal(p, live.pop()); },
    __qq_tbl: {get: () => (cb, p, n) => {
        const data = new Uint8Array(mem.buffer, Number(p), Number(n));
        return seen.push(new TextDecoder().decode(data));
    }}
}}).env;
bridge.web_on_text(bridge.web_body(), 1, 2);
const edge = "雪".repeat(65536);
input("warm");
input("outer");
input(edge);
input(edge + "!");
assert.deepEqual(seen.slice(0, 3), ["warm", "nested", "outer"]);
assert.ok(seen.length === 5 && seen[3] === edge && seen[4] === edge + "!");
assert.equal(live.length, 0);
assert.equal(env.sys_random(0, 0), 0);
for (crypto of [undefined, {}, {getRandomValues(){throw Error()}}])
    assert.equal(env.sys_random(4, 1), -1);
crypto = {getRandomValues(s){s.fill(42)}};
assert.equal(env.sys_random(4, 1), 0);
assert.equal(new Uint8Array(mem.buffer)[4], 42);
const unavailable = -(1n << 63n);
assert.equal(env.sys_unix_ms(), -1n);
assert.equal(env.sys_clock_ms(0), unavailable);
for (const [t, result] of [[-2, -1n], [-1, -1n], [0, 0n], [1700000000123, 1700000000123n], [NaN, -1n], [2**53, -1n]]) {
    Date = {now: () => t};
    assert.equal(env.sys_unix_ms(), result);
    assert.equal(env.sys_clock_ms(0), Number.isSafeInteger(t) ? BigInt(t) : unavailable);
    assert.equal(env.sys_clock_ms(1), unavailable);
}
"""
            subprocess.run(["node", "--input-type=module"], input=js, text=True, check=True, timeout=30)


def check_input_lifetime(qq: Path) -> None:
    source = """import std/web
mut held str
remember(s str) uses state: held=s
read_held() byte uses mem state:
 if held.len == 0: return 0
 held[0]
main() uses io state:
 e=web.node(web.body(),\"input\",\"q\")
 web.on_input(e,remember)
"""
    with tempfile.TemporaryDirectory() as tmp:
        app = Path(tmp) / "input_lifetime.qq"
        app.write_text(source, encoding="utf-8")
        p = subprocess.run([qq, "check", app], cwd=ROOT,
                           env=dict(os.environ, QQ_STD=str(ROOT / "std")),
                           capture_output=True, text=True, timeout=30)
        if p.returncode == 0 or "E122" not in p.stderr:
            raise ValueError(f"expected web input lifetime diagnostic E122: {p.stderr!r}")


def check(qq: Path, release: bool, gpu: bool) -> None:
    # Each row ends with the pointer outside so hover colors cannot mask lost state.
    gestures = [
        ("gain", (280, 73)), ("offset", (297, 94)), ("channels", (297, 194)),
        ("cross", (24, 173), (24, 113)), ("reset", (78, 218)),
        ("volume", (180, 33), (245, 33)),
        # A release can arrive beyond the last move of a captured drag.
        ("release", (180, 33), (210, 33), (245, 33)), ("fps", (297, 53)),
        ("dark", (24, 113)), ("mute", (24, 173)), ("apply", (30, 218)),
        ("edit", (150, 73)), ("restore", (78, 218)),
    ]
    events, frames = [], {}
    for key, start, *end in gestures:
        x, y = start
        a, b = end[0] if end else start
        u, v = end[-1] if end else start
        events += [f"pointer:#ui=down,{x},{y}", f"pointer:#ui=move,{a},{b}",
                   f"pointer:#ui=up,{u},{v}", "pointer:#ui=move,0,0"]
        frames[key] = 3 + len(events)
    cmd = [qq, "run", "-t", "web", "--strict-borrows", *(["--release"] if release else []), "examples/web_ui.qq"]
    env = dict(os.environ, QQ_STD=str(ROOT / "std"), QQ_WEB_TRACE="1", QQ_WEB_EVENTS=";".join(events),
               QQ_WEB_GPU="1" if gpu else "0")
    p = subprocess.run(cmd, cwd=ROOT, env=env, capture_output=True, text=True, timeout=30)
    if p.returncode or "WEB_UI_OK" not in p.stdout:
        raise ValueError(f"web UI failed with exit {p.returncode}: {p.stdout!r} {p.stderr!r}")
    trace, = [json.loads(line[10:]) for line in p.stderr.splitlines() if line.startswith("WEB_TRACE ")]
    canvas, = trace
    draws = canvas["draws"]
    if canvas["id"] != "ui" or len(draws) != 4 + len(events):
        raise ValueError(f"unexpected canvas {canvas['id']!r} with {len(draws)} frames")
    if gpu:
        if canvas["backend"] != "webgpu" or canvas["pipelines"] != 1 or canvas["submits"] != len(draws):
            raise ValueError("unexpected WebGPU backend, pipeline or submission counts")
        if canvas["bitmapsCreated"] != 0 or canvas["bitmapsClosed"] != 0:
            raise ValueError("WebGPU should draw directly without creating bitmaps")
        if any(d["op"] != "gpu_draw" or d["verts"] != 4 or d["bytes"] != 64 * d["instances"] for d in draws):
            raise ValueError("unexpected WebGPU draw shape")
        if draws[3]["instances"] != draws[0]["instances"] + 1:
            raise ValueError("the final startup frame should draw one more instance")
    elif any(d["op"] != "blit" or d["len"] != 320 * 240 * 4 for d in draws):
        raise ValueError("unexpected Canvas2D frame shape")
    # WebGPU hashes the submitted rectangles. Canvas2D hashes pixels.
    crc = [d["crc"] for d in draws]
    if crc[0] != crc[1] or crc[1] == crc[3]:
        raise ValueError(f"unexpected startup frame checksums: {crc[:4]}")
    idle = {"start": crc[3], **{name: crc[i] for name, i in frames.items()}}
    same = {"cross": "channels", "reset": "start", "release": "volume", "apply": "mute", "restore": "apply"}
    prev = "start"
    for key in frames:
        if key in same:
            if idle[key] != idle[same[key]]:
                raise ValueError(f"{key} should reproduce the {same[key]} frame: {idle!r}")
        elif idle[key] == idle[prev]:
            raise ValueError(f"{key} should change the {prev} frame: {idle!r}")
        prev = key
    print("release" if release else "dev", "WebGPU" if gpu else "Canvas2D",
          len(gestures), "gestures,", len(draws), "frames passed")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    check_boot(args.qq.resolve())
    check_input_lifetime(args.qq.resolve())
    for mode in (False, True):
        check_output(args.qq.resolve(), mode)
        check_input(args.qq.resolve(), mode)
        for gpu in (False, True):
            check(args.qq.resolve(), mode, gpu)
