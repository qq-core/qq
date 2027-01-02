#!/usr/bin/env python3
"""Exercise WASI Preview 1 transfer and clock interruptions."""

import argparse
from pathlib import Path
import shutil
import tempfile

from wasm_wasi import ROOT, build, require, run


def check_interrupted_io(qq, node, root, release):
    wasm, _ = build(qq, root, "interrupted_io", '''
main() int uses io mem:
 data byte[4]
 if read_fd(0,data.ptr,0)!=0||pread_fd(0,data.ptr,0,0)!=-1: return 11
 if write_fd(4,data.ptr,0)!=0||pwrite_fd(4,data.ptr,0,0)!=0: return 12
 if read_fd(4,data.ptr,0)!=-1||write_fd(5,data.ptr,0)!=-1: return 13
 if read_fd(0,data.ptr,data.len)!=2: return 21
 if pread_fd(4,&data[2],2,7)!=1: return 22
 if (data[..3] as str)!="abc": return 23
 if write_fd(1,data.ptr,3)!=2: return 24
 if pwrite_fd(4,data.ptr,3,11)!=1: return 25
 puts("line")
 0
''', release)
    source = r'''
const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const mod = new WebAssembly.Module(readFileSync(process.argv[1]))
const steps = [
  ['read', 0, 4, null, [97, 98], 2, 2],
  ['pread', 4, 2, 7n, [99], 1, 2],
  ['write', 1, 3, null, 'abc', 2, 2],
  ['pwrite', 4, 3, 11n, 'abc', 1, 2],
  ['write', 1, 5, null, 'line\n', 2, 0],
  ['write', 1, 3, null, 'ne\n', 3, 2],
]
let inst, firstPtr, step = 0, attempt = 0, queries = 0
function transfer(kind, fd, iov, count, out, offset = null) {
  const [expectedKind, expectedFd, size, expectedOffset, data, done, interrupts] = steps[step]
  const view = new DataView(inst.exports.memory.buffer)
  const ptr = view.getUint32(iov, true)
  assert.deepEqual([kind, fd, count, view.getUint32(iov + 4, true), offset],
                   [expectedKind, expectedFd, 1, size, expectedOffset])
  if (attempt === 0) firstPtr = ptr
  else assert.equal(ptr, firstPtr)
  assert.equal(view.getUint32(out, true), 0)
  const bytes = new Uint8Array(view.buffer, ptr, size)
  if (typeof data === 'string') assert.deepEqual(Buffer.from(bytes), Buffer.from(data))
  if (attempt++ < interrupts) {
    view.setUint32(out, 0xffffffff, true)
    return 27
  }
  if (Array.isArray(data)) bytes.set(data)
  view.setUint32(out, done, true)
  step++
  attempt = 0
  return 0
}
const wasi_snapshot_preview1 = {
  fd_fdstat_get(fd, out) {
    if (queries++ % 3 !== 2) return 27
    if (fd !== 0 && fd !== 4) return 8
    // stdin is a stream. The append handle allows writes and seeks.
    const view = new DataView(inst.exports.memory.buffer)
    view.setBigUint64(out + 8, fd === 0 ? 2n : 68n, true)
    return 0
  },
  fd_read: (fd, iov, count, out) => transfer('read', fd, iov, count, out),
  fd_write: (fd, iov, count, out) => transfer('write', fd, iov, count, out),
  fd_pread: (fd, iov, count, off, out) => transfer('pread', fd, iov, count, out, off),
  fd_pwrite: (fd, iov, count, off, out) => transfer('pwrite', fd, iov, count, out, off),
  proc_exit(code) { assert.fail('unexpected exit ' + code) }
}
inst = new WebAssembly.Instance(mod, {wasi_snapshot_preview1})
assert.equal(inst.exports.main(), 0n)
assert.equal(queries, 18)
assert.equal(step, steps.length)
'''
    result = run([node, "-e", source, str(wasm)])
    require(result.returncode == 0, result.stderr.decode())


def check_sleep(qq, node, root, release):
    wasm, _ = build(qq, root, "sleep", '''
import std/sync

mut _once sync.Once=sync.once()

finish() uses sync state: _once.finish()
pause(ns uint) uses sync: sleep_ns(ns)
sample() uint uses io: clock_ns()
main() int uses sync state:
 if !_once.begin(): return 1
 if _once.begin(): return 2
 if _once.begin(): return 3
 0
''', release, exports=("finish", "pause", "sample"))
    source = r'''
const assert = require('node:assert/strict')
const {readFileSync} = require('node:fs')
const mod = new WebAssembly.Module(readFileSync(process.argv[1]))
let guest, now = 100n, steps = []
const wasi_snapshot_preview1 = {
  proc_exit(code) { assert.fail('unexpected exit ' + code) },
  fd_write() { assert.fail('unexpected output') },
  clock_time_get(id, precision, out) {
    assert.equal(id, 1)
    new DataView(guest.memory.buffer).setBigUint64(out, now, true)
    return 0
  },
  poll_oneoff(sub, event, count, out) {
    const v = new DataView(guest.memory.buffer)
    assert.equal(count, 1)
    assert.equal(v.getUint32(out, true), 0)
    assert.equal(v.getUint8(sub + 8), 0)
    assert.equal(v.getUint32(sub + 16, true), 1)
    assert.equal(v.getUint16(sub + 40, true), 0)
    const duration = v.getBigUint64(sub + 24, true)
    const {want, elapsed = 0n, error, status = 0, kind = 0, finish} = steps.shift()
    if (finish) {
      assert(duration > 0n)
      guest.finish()
      now += duration
    } else {
      assert.equal(duration, want)
      now += elapsed
    }
    if (error === 27) assert.equal(guest.sample(), now)
    if (error !== undefined) return error
    v.setUint32(out, 1, true)
    v.setBigUint64(event, v.getBigUint64(sub, true), true)
    v.setUint8(event + 10, kind)
    v.setUint16(event + 8, status, true)
    return 0
  }
}
guest = new WebAssembly.Instance(mod, {wasi_snapshot_preview1}).exports
// Publish while the second caller waits. The completed path must never poll.
steps = [{finish: true}]
assert.equal(guest.main(), 0n)
assert.equal(steps.length, 0)
guest.pause(0n)
// Interrupt the call, interrupt the event, wake early, then overshoot across clock wrap.
const large = 0xffff_ffff_ffff_fff0n
steps = [
  {want: large, elapsed: 10n, error: 27},
  {want: large - 10n, elapsed: 10n, status: 27},
  {want: large - 20n, elapsed: large - 27n},
  {want: 7n, elapsed: 100n},
]
guest.pause(large)
assert.equal(steps.length, 0)
for (const result of [{error: 28}, {status: 28}, {error: 0}, {kind: 1}]) {
  steps = [{want: 302n, ...result}]
  guest.pause(302n)
  assert.equal(steps.length, 0)
}
// A frozen host clock must not turn an early wake into an infinite loop.
steps = Array(128).fill({want: 1n})
guest.pause(1n)
assert(steps.length > 0 && steps.length < 128)
'''
    result = run([node, "-e", source, str(wasm)])
    require(result.returncode == 0, result.stderr.decode())


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--node", default=shutil.which("node"))
    args = parser.parse_args()
    if not args.node:
        parser.error("node is required")
    with tempfile.TemporaryDirectory(prefix="qq_wasi_interrupt_") as directory:
        root = Path(directory)
        for release in (False, True):
            check_interrupted_io(args.qq.resolve(), args.node, root, release)
            check_sleep(args.qq.resolve(), args.node, root, release)
    print("WASI checked and release interrupted transfers and timer waits passed")


if __name__ == "__main__":
    main()
