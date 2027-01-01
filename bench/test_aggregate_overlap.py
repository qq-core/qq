#!/usr/bin/env python3
"""Check overlapping aggregate stores at scalar, vector and runtime copy widths."""

import argparse
import hashlib
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner


ROOT = Path(__file__).resolve().parents[1]
WIDTHS = (1, 2, 3, 4, 5, 7, 8, 9, 15, 16, 17, 24, 31, 32, 33, 40, 48, 56, 63, 64, 65, 127, 128, 129)
WASM_RUNNER = """
const code = require("node:fs").readFileSync(process.argv[1])
const env = {trap(value) { throw new Error("qq trap " + value) }}
const exports = new WebAssembly.Instance(new WebAssembly.Module(code), {env}).exports
exports.__qq_init?.()
process.exit(Number(exports.main()))
"""
PRELUDE = """
struct MethodRow: buf byte[3]
struct MethodBox: value MethodRow
MethodBox.write(v MethodRow) uses mem: store(&value, v)

mut order uint = 0
pattern(i uint) byte: (31*i + 7) as byte

dst(p *byte) *byte uses state:
 order = order*10 + 1
 p

src(p const *byte) const *byte uses state:
 order = order*10 + 2
 p
"""


def program():
    helpers = [PRELUDE]
    body = ["main() int uses state mem:"]
    for n in WIDTHS:
        # Keep arguments live across each store, including stack-passed arguments.
        helpers.append(f"""
struct Row{n}: buf byte[{n}]
put{n}(s const *Row{n}, a, b word, d *Row{n}, c, e, f, g, h, k word) word uses mem:
 store(d, load(s))
 a*17 + b*19 + c*23 + e*29 + f*31 + g*37 + h*41 + k*43

check{n}(s, d uint) uses mem:
 buf byte[{n+18}]
 for i..buf.len: buf[i] = pattern(i)
 trust:
  p = (buf.ptr + s) as const *Row{n}
  q = (buf.ptr + d) as *Row{n}
  v = put{n}(p, 1, 2, q, 3, 4, 5, 6, 7, 8)
  assert(v == {sum(i*c for i,c in enumerate((17,19,23,29,31,37,41,43),1))})
 for i..buf.len:
  pos = if i >= d && i < d+{n}: s + (i - d) else: i
  assert(buf[i] == pattern(pos))
""")
        body.append(f""" for i in 1..9:
  check{n}(i, i+1)
  check{n}(i+1, i)
  check{n}(i, i+8)
  check{n}(i+8, i)
  check{n}(i, i)""")
    body.append("""
 buf byte[4] = [1, 2, 3, 4]
 trust: store(dst(buf.ptr + 1) as *Row3, load(src(buf.ptr) as const *Row3))
 assert(order == 12)
 assert(buf[0] == 1 && buf[1] == 1 && buf[2] == 2 && buf[3] == 3)
 data byte[4] = [1, 2, 3, 4]
 trust:
  p = data.ptr as const *MethodRow
  q = (data.ptr + 1) as *MethodBox
  q.write(*p)
 assert(data[0] == 1 && data[1] == 1 && data[2] == 2 && data[3] == 3)
 return 7
""")
    return "\n".join(helpers + body)


ASSIGN = PRELUDE + """
struct Row: buf byte[WIDTH]

assign(d *byte, s const *byte, kind uint) uses mem state:
 if kind == 0: *(dst(d) as *Row) = *(src(s) as const *Row)
 elif kind == 1: *(d as *byte[WIDTH]) = *(s as const *byte[WIDTH])
 elif kind == 2: (d as *Row)[0] = (s as const *Row)[0]
 elif kind == 3: (d as *Row).buf = (s as const *Row).buf
 else: (d as *Row).buf = ((*(s as const *Row))?).buf

check(s, d, kind uint) uses mem state:
 buf byte[SPACE]
 for i..buf.len: buf[i] = pattern(i)
 order = 0
 trust: assign(buf.ptr + d, buf.ptr + s, kind)
 if kind == 0: assert(order == 12)
 for i..buf.len:
  pos = if i >= d && i < d+sizeof(Row): s + (i - d) else: i
  assert(buf[i] == pattern(pos))

struct Area: pad byte[8], value ?Row, tail byte[8]

fill(d *byte, s const *byte) uses mem state:
 for _..2: *(dst(d) as *?Row) ??= *(src(s) as const *Row)

optional(s uint) uses mem state:
 a Area
 order = 0
 trust:
  p = (&a) as *byte
  for i..a.pad.len + sizeof(Row): p[i] = pattern(i)
  before = *((p + s) as const *Row)
  fill(p + a.pad.len, p + s)
  assert(order == 121)
  if row = a.value:
   for i..row.buf.len: assert(row.buf[i] == before.buf[i])
  else: assert(false)
 for i..a.pad.len: assert(a.pad[i] == pattern(i) && a.tail[i] == 0)

packed struct Cell: value ?Row

install(p *Cell, index const *byte, row Row) uses mem:
 p[index[0]].value ??= row

packed_index() uses mem:
 cells Cell[2]
 row Row
 row.buf[0] = 1
 trust: install(&cells[0], (&cells[0]) as const *byte, row)
 if x = cells[0].value: assert(x.buf[0] == 1)
 else: assert(false)
 if y = cells[1].value: assert(false)

struct Pair: row Row, tail byte

projected() uses mem:
 a Pair
 for i..a.row.buf.len: a.row.buf[i] = pattern(i)
 trust:
  p = (&a) as *byte
  *((p + 1) as *Row) = (a?).row
  for i..sizeof(Row): assert(((&a) as *byte)[i + 1] == pattern(i))

shift_view(d *str, s const *bytes) uses mem:
 *d = (*s) as str

view() uses mem:
 storage uint[3]
 text str = "hello"
 for i..2:
  s = i * 8
  d = 8 - s
  trust:
   *((storage.ptr + s) as *bytes) = text as bytes
   shift_view((storage.ptr + d) as *str, (storage.ptr + s) as const *bytes)
   result = *((storage.ptr + d) as const *str)
   assert(result.len == text.len && result.ptr == text.ptr)

main() uses mem state:
 for kind..5:
  check(0, 1, kind)
  check(1, 0, kind)
  check(2, 2, kind)
  check(0, 8, kind)
  check(8, 0, kind)
 for s..10: optional(s)
 packed_index()
 projected()
 view()
"""


def check_c11(qq, tmp):
    src, code, exe = (tmp / name for name in ("assign.qq", "assign.c", "assign"))
    for width in (33, 257):
        program = ASSIGN.replace("WIDTH", str(width)).replace("SPACE", str(width + 9))
        src.write_text(program, encoding="utf-8")
        subprocess.run([qq, "build", "--release", "-t", "c11", "-o", code, src], check=True, timeout=60)
        subprocess.run(["cc", "-std=c11", "-O2", code, "-o", exe, "-lm"], check=True, timeout=60)
        subprocess.run([exe], check=True, timeout=20)
    print("C11 passed overlapping aggregates, views, optional payloads and operand order")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix="qq_aggregate_overlap_") as temp:
        check_c11(args.qq.resolve(), Path(temp))
        source = Path(temp) / "overlap.qq"
        source.write_text(program(), encoding="utf-8")
        targets = {target: direct_runner(target, ROOT) for target in ("x86_64-linux", "aarch64-linux")}
        targets["wasm32"] = ("node", "-e", WASM_RUNNER)
        for target, runner in targets.items():
            if not (runner is not None):
                raise AssertionError(f"requires a {target} runner")
            for mode in ("dev", "release"):
                binary = source.parent / f"{target}-{mode}"
                receipt = binary.with_suffix(".json")
                flags = ["--release"] if mode == "release" else []
                cmd = [args.qq.resolve(), "build", *flags, "-t", target, "--verify-output",
                       "--receipt", receipt, "-o", binary, source]
                subprocess.run(cmd, cwd=ROOT, env=dict(os.environ, QQ_STD=str(ROOT / "std")), check=True, timeout=60)
                proof = json.loads(receipt.read_text(encoding="utf-8"))
                digest = hashlib.sha256(binary.read_bytes()).hexdigest()
                if not (proof["backend_verified"] and proof["artifact_sha256"] == digest):
                    raise AssertionError(proof)
                if not (proof["target"] == target and proof["release"] == (mode == "release")):
                    raise AssertionError(proof)
                run = subprocess.run([*runner, binary], capture_output=True, timeout=20)
                if not ((run.returncode, run.stdout, run.stderr) == (7, b"", b"")):
                    raise AssertionError((target, mode, run))
                print(f"{target} {mode} passed {len(WIDTHS)*40} aggregate stores and argument evaluation")


if __name__ == "__main__":
    main()
