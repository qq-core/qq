const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const { compileFunction } = require('node:vm')

const filename = require.resolve('./extension')
const load = compileFunction(readFileSync(filename, 'utf8'), ['require', 'module'], { filename })

function deferred() {
  let resolve, reject
  const promise = new Promise((yes, no) => { resolve = yes; reject = no })
  return { promise, resolve, reject }
}

function fixture() {
  const starts = [], warnings = [], held = new Map()
  let configured, trusted, restart, running
  const workspace = {
    isTrusted: false,
    getConfiguration: () => ({ get: () => configured }),
    onDidGrantWorkspaceTrust: callback => { trusted = callback }
  }
  class LanguageClient {
    constructor(_id, _name, { command }) { this.command = command }
    start() {
      assert.equal(running, undefined, 'only one client starts at a time')
      running = this
      starts.push(this.command)
      const slot = held.get(this.command)
      if (slot) {
        held.delete(this.command)
        slot.entered.resolve()
        return slot.done.promise
      }
    }
    async dispose() {
      assert.equal(running, this)
      running = undefined
    }
  }
  const mocks = {
    vscode: {
      workspace,
      window: { createOutputChannel: () => ({ warn: message => warnings.push(message) }) },
      commands: { registerCommand(name, callback) { if (name === 'qq.restartServer') restart = callback } }
    },
    './reading': { activate() {} },
    './debug': { activate() {} },
    'vscode-languageclient/node': { LanguageClient }
  }
  const extension = { exports: {} }
  load(id => Object.hasOwn(mocks, id) ? mocks[id] : require(id), extension)
  return {
    starts, warnings,
    get running() { return running?.command },
    activate: () => extension.exports.activate({ subscriptions: [] }),
    grantTrust: () => { workspace.isTrusted = true; return trusted() },
    restart: command => { configured = command; return restart() },
    setPath: command => { configured = command },
    deactivate: extension.exports.deactivate,
    hold(command) {
      const entered = deferred(), done = deferred()
      held.set(command, { entered, done })
      return {
        entered: entered.promise,
        release: done.resolve,
        fail() {
          assert.equal(running?.command, command)
          running = undefined
          done.reject(new Error('Client startup failed'))
        }
      }
    }
  }
}

function expectStart(slot, restart) {
  return Promise.race([
    slot.entered,
    restart.then(() => assert.fail('Restart finished before starting the requested executable'))
  ])
}

async function checkRestarts() {
  const editor = fixture()
  await editor.activate()
  assert.deepEqual(editor.starts, [])
  await editor.grantTrust()
  await editor.restart('/idle/qq')
  await editor.restart('/idle/qq')
  assert.deepEqual(editor.starts, ['qq', '/idle/qq', '/idle/qq'])

  const slow = editor.hold('/slow/qq')
  const first = editor.restart('/slow/qq')
  await slow.entered
  assert.equal(editor.restart('/slow/qq'), first)
  const latest = editor.hold('/latest/qq')
  const skipped = editor.restart('/skipped/qq')
  const last = editor.restart('/latest/qq')
  assert.equal(editor.restart('/latest/qq'), last)
  editor.setPath('/unrequested/qq')
  slow.release()
  await expectStart(latest, last)
  latest.release()
  await Promise.all([first, skipped, last])
  assert.deepEqual(editor.starts.slice(3), ['/slow/qq', '/latest/qq'])
  assert.equal(editor.running, '/latest/qq')

  const finishing = editor.hold('/finishing/qq')
  const before = editor.restart('/finishing/qq')
  await finishing.entered
  finishing.release()
  // Deliver a request after the drain's final path check and before a separate cleanup callback.
  const after = new Promise(resolve => queueMicrotask(() => queueMicrotask(() => resolve(editor.restart('/after/qq')))))
  await Promise.all([before, after])
  assert.deepEqual(editor.starts.slice(5), ['/finishing/qq', '/after/qq'])
  await editor.deactivate()
  assert.equal(editor.running, undefined)
}

async function checkFailedStart() {
  const editor = fixture()
  await editor.activate()
  await editor.grantTrust()
  const failed = editor.hold('/failed/qq')
  const first = editor.restart('/failed/qq')
  await failed.entered
  const recovery = editor.hold('/recovery/qq')
  const retry = editor.restart('/recovery/qq')
  const shutdown = editor.deactivate()
  failed.fail()
  await expectStart(recovery, retry)
  assert.equal(editor.running, '/recovery/qq')
  recovery.release()
  await Promise.all([first, retry, shutdown])
  assert.deepEqual(editor.starts, ['qq', '/failed/qq', '/recovery/qq'])
  assert.equal(editor.warnings.length, 1)
  assert.equal(editor.running, undefined)
}

async function checkExtension() {
  let timer
  try {
    await Promise.race([
      (async () => { await checkRestarts(); await checkFailedStart() })(),
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('Timed out waiting for the language server restart tests')), 5000)
      })
    ])
  } finally {
    clearTimeout(timer)
  }
}

module.exports = checkExtension
if (require.main === module) checkExtension().catch(error => {
  console.error(error)
  process.exitCode = 1
})
