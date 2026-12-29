const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const mod = new WebAssembly.Module(readFileSync(process.argv[2]))
const bytesLimit = 16 * 1024 * 1024
const entriesLimit = 1_000_000
const cookies = [0n, 0xfffffffffffffffan, 5n, 0x8000000000000042n, 1n, 37n]
const files = new Map([
  ['reuse', [[4, Buffer.from('x')]]],
  ['close-error', [[4, Buffer.from('x')]]],
  ['mixed', [[3, Buffer.from('.')], [3, Buffer.from('..')], [4, Buffer.alloc(5000, 'a')],
             [3, Buffer.alloc(3200, 'b')], [7, Buffer.from('s')]]],
  ['header', [[4, Buffer.alloc(4065, 'c')], [7, Buffer.from('next')]]],
  ['exact', [[255, Buffer.alloc(4072, 'd')]]],
  ['byte-bound', [[4, Buffer.alloc(bytesLimit - 2, 'e')]]],
  ['byte-over', [[4, Buffer.alloc(bytesLimit - 3, 'f')], [4, Buffer.from('x')]]],
])
const failures = new Set(['short', 'over-report', 'read-error', 'unchanged', 'empty-name'])
const trace = new Map(['mixed', 'header', 'exact'].map(path => [path, []]))
const visits = new Map()
const numericName = Buffer.alloc(7)
let inst, initialPages, openPath = null, interrupts = 0

function path_open(fd, lookup, path, len, flags, rights, inherit, fdflags, out) {
  assert.equal(openPath, null)
  assert.deepEqual([fd, lookup, flags, rights, inherit, fdflags], [3, 1, 2, 0x4000n, 0n, 0])
  const mem = inst.exports.memory.buffer
  openPath = Buffer.from(mem, path, len).toString()
  assert(files.has(openPath) || failures.has(openPath) || /^entry-(bound|over)$/.test(openPath), openPath)
  if (openPath === 'reuse' || openPath === 'close-error') assert.equal(mem.byteLength, initialPages)
  visits.set(openPath, (visits.get(openPath) || 0) + 1)
  new DataView(mem).setUint32(out, 4, true)
  return 0
}

function fd_close(fd) {
  assert.equal(fd, 4)
  assert(openPath)
  const rc = openPath === 'close-error' ? 29 : 0
  openPath = null
  return rc
}

function fd_readdir(fd, ptr, cap, signedCookie, out) {
  assert.equal(fd, 4)
  assert(openPath)
  const mem = inst.exports.memory.buffer
  const view = new DataView(mem)
  const bytes = new Uint8Array(mem)
  const cookie = BigInt.asUintN(64, signedCookie)
  trace.get(openPath)?.push([cap, cookie])
  if (openPath === 'mixed' && interrupts++ === 0) {
    view.setUint32(out, 0xffffffff, true)
    return 27
  }
  if (failures.has(openPath)) {
    assert.equal(cookie, 0n)
    if (openPath === 'read-error') return 29
    if (openPath === 'short') view.setUint32(out, 10, true)
    if (openPath === 'over-report') view.setUint32(out, cap + 1, true)
    if (openPath === 'unchanged' || openPath === 'empty-name') {
      const unchanged = openPath === 'unchanged'
      view.setBigUint64(ptr, unchanged ? cookie : 10n, true)
      view.setUint32(ptr + 16, unchanged ? 1 : 0, true)
      view.setUint8(ptr + 20, 4)
      if (unchanged) view.setUint8(ptr + 24, 120)
      view.setUint32(out, unchanged ? 25 : 24, true)
    }
    return 0
  }
  const sequence = files.get(openPath)
  let index = sequence ? cookies.indexOf(cookie) : Number(cookie)
  const total = sequence ? sequence.length : entriesLimit + Number(openPath === 'entry-over')
  assert(index >= 0 && index <= total, [openPath, cookie])
  let used = 0
  for (; index < total && used < cap; index++) {
    const start = ptr + used, remaining = cap - used
    if (remaining < 24) {
      // A host can leave a partial header untouched.
      used = cap
      break
    }
    const next = sequence ? cookies[index + 1] : BigInt(index + 1)
    if (!sequence) numericName.write(index.toString(16).padStart(7, '0'))
    const [type, name] = sequence ? sequence[index] : [4, numericName]
    view.setBigUint64(start, next, true)
    view.setUint32(start + 16, name.length, true)
    view.setUint8(start + 20, type)
    const size = Math.min(name.length, remaining - 24)
    bytes.set(name.subarray(0, size), start + 24)
    used += size + 24
  }
  view.setUint32(out, used, true)
  return 0
}

const stopped = new Error("guest exit")
let status
const wasi_snapshot_preview1 = {
  path_open, fd_close, fd_readdir,
  fd_write() { assert.fail('unexpected guest output') },
  proc_exit(code) { status = code; throw stopped },
}
inst = new WebAssembly.Instance(mod, { wasi_snapshot_preview1 })
initialPages = inst.exports.memory.buffer.byteLength
assert.throws(() => inst.exports._start(), error => error === stopped)
assert.equal(status, 0)
assert.equal(openPath, null)
assert.equal(visits.get('reuse'), 96)
assert.equal(visits.get('close-error'), 96)
assert.deepEqual(trace.get('mixed'), [[4096, 0n], [4096, 0n], [4096, 5n], [5024, 5n], [5024, cookies[3]]])
assert.deepEqual(trace.get('header'), [[4096, 0n], [4096, cookies[1]]])
assert.deepEqual(trace.get('exact'), [[4096, 0n], [4096, cookies[1]]])
