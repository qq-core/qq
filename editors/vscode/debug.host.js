// Run from bench/test_vscode_debug.py in an isolated extension host.
const assert = require('node:assert/strict')
const vscode = require('vscode')
const { commands, debug, window, workspace } = vscode

function deferred() {
  let resolve
  const promise = new Promise(done => { resolve = done })
  return { promise, resolve }
}

async function until(event, signal) {
  let timer
  try {
    return await Promise.race([
      signal.promise,
      new Promise((_, reject) => {
        timer = setTimeout(() => reject(new Error('Timed out waiting for ' + event)), 45000)
      })
    ])
  } finally {
    clearTimeout(timer)
  }
}

async function launch(doc, command, inline = '') {
  const breakpoint = deferred()
  const step = deferred()
  const ended = deferred()
  const closed = deferred()
  let session, exitCode, failure
  const tracker = debug.registerDebugAdapterTrackerFactory('qq', {
    createDebugAdapterTracker(current) {
      session = current
      return {
        onExit(code) { closed.resolve(code) },
        onDidSendMessage(message) {
          if (message.success === false) failure = message.message ?? message.command
          if (message.event === 'stopped') {
            if (message.body.reason === 'step') step.resolve(message.body)
            else breakpoint.resolve(message.body)
          }
          if (message.event === 'exited') exitCode = message.body.exitCode
        }
      }
    }
  })
  const sub = debug.onDidTerminateDebugSession(s => {
    if (s !== session) return
    breakpoint.resolve()
    step.resolve()
    ended.resolve()
  })
  try {
    const editor = await window.showTextDocument(doc)
    const text = doc.getText()
    const testOffset = inline ? text.lastIndexOf('test "' + inline + '"') : text.indexOf('assert(inner(')
    assert(testOffset >= 0)
    const at = doc.positionAt(testOffset)
    editor.selection = new vscode.Selection(at, at)
    if (command === 'launch') {
      const source = doc.lineAt(at).text
      const prefix = source.slice(0, at.character)
      assert.equal(await debug.startDebugging(workspace.getWorkspaceFolder(doc.uri), {
        type: 'qq', name: 'Second test', request: 'launch', program: 'program.qq',
        direct: process.platform === 'linux' && ['x64', 'arm64', 'riscv64'].includes(process.arch),
        testLine: at.line + 1, testColumn: Buffer.byteLength(prefix) + 1
      }), true)
    } else if (command === 'workbench.action.debug.start') {
      // Trigger VS Code's F5 command with no launch.json.
      void commands.executeCommand(command).then(undefined, error => {
        failure = error.message
        breakpoint.resolve()
      })
    } else {
      assert.equal(await commands.executeCommand(command), true)
    }
    const stop = await until('source breakpoint', breakpoint)
    assert.equal(stop?.reason, 'breakpoint', failure)
    const threadId = stop.threadId
    const frames = await session.customRequest('stackTrace', { threadId })
    const top = frames.stackFrames[0]
    assert.equal(top.line, 3)
    assert.equal(top.source.path, doc.fileName)
    const { scopes } = await session.customRequest('scopes', { frameId: top.id })
    const values = new Map()
    for (const scope of scopes) {
      if (!/^(locals|arguments)$/i.test(scope.name)) continue
      const result = await session.customRequest('variables', { variablesReference: scope.variablesReference })
      for (const v of result.variables) values.set(v.name, v.value)
    }
    assert.equal(values.get('doubled'), '12')
    assert.equal(values.get('n'), '6')
    const watch = await session.customRequest('evaluate', {
      expression: 'doubled + n', frameId: top.id, context: 'watch'
    })
    assert.equal(watch.result, '18')
    const expected = command === 'qq.debugTest' || command === 'launch' ? '"test"' : '"program"'
    assert.equal(values.get('text'), expected)
    await session.customRequest('next', { threadId })
    assert.equal((await until('step', step))?.reason, 'step', failure)
    await session.customRequest('continue', { threadId })
    await until('session end', ended)
    assert.equal(exitCode, 0, failure)
    assert.equal(await until('adapter shutdown', closed), 0)
    console.log('PASS', vscode.version, command, inline ? 'same line' : '')
  } finally {
    tracker.dispose()
    sub.dispose()
    if (session && debug.activeDebugSession === session) await debug.stopDebugging(session)
  }
}

async function run() {
  const folder = workspace.workspaceFolders[0]
  const doc = await workspace.openTextDocument(vscode.Uri.joinPath(folder.uri, 'program.qq'))
  await window.showTextDocument(doc)
  assert.equal(doc.languageId, 'qq')
  await vscode.extensions.getExtension('a1eksis.qq').activate()
  const location = new vscode.Location(doc.uri, new vscode.Position(2, 0))
  debug.addBreakpoints([new vscode.SourceBreakpoint(location)])
  for (const command of ['workbench.action.debug.start', 'qq.debugFile', 'qq.debugTest']) {
    await launch(doc, command)
  }
  await launch(doc, 'qq.debugTest', 'same ☃')
  await launch(doc, 'launch', 'same ☃')
  await launch(doc, 'qq.debugTest', 'after string')
}

module.exports = { run }
