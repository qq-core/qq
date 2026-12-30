const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { WASI } = require('node:wasi')
const [file, folder, resize, tell] = process.argv.slice(2)
const wasi = new WASI({ version: 'preview1', preopens: { '/': folder }, returnOnExit: true })
const host = wasi.wasiImport
const {path_open, fd_seek} = host
let guest
// Exercise a host that accepts cursor queries only through fd_tell.
if (tell === '0') host.fd_seek = (fd, delta, how, out) =>
  how === 1 && delta === 0n ? 76 : fd_seek(fd, delta, how, out)
host.path_open = (...args) => {
  const append = args[7] === 1
  const denied = (tell === '1' ? 32n : 0n) | (resize === '1' && append ? 0x400000n : 0n)
  if (denied) {
    // Restrict new handles without changing the directory's own rights.
    const fd = args[0], info = 96
    assert.equal(host.fd_fdstat_get(fd, info), 0)
    const view = new DataView(guest.exports.memory.buffer)
    const base = view.getBigUint64(info + 8, true)
    const inherited = view.getBigUint64(info + 16, true)
    if (denied & inherited) assert.equal(host.fd_fdstat_set_rights(fd, base, inherited & ~denied), 0)
  }
  const rc = path_open(...args)
  if (!rc && append) assert.equal(args[5] & 0x400020n, 0x400020n & ~denied)
  return rc
}
const mod = new WebAssembly.Module(readFileSync(file))
guest = new WebAssembly.Instance(mod, { wasi_snapshot_preview1: host })
process.exitCode = wasi.start(guest)
