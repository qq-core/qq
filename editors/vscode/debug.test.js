// Run with node --test debug.test.js. Exercise the same callbacks as the extension host.
const assert = require('node:assert/strict')
const { readFileSync } = require('node:fs')
const path = require('node:path')
const { test } = require('node:test')
const { compileFunction } = require('node:vm')

const filename = require.resolve('./debug')
const load = compileFunction(readFileSync(filename, 'utf8'), ['require', 'module'], { filename })

function fixture() {
  const commands = new Map()
  const folder = { uri: { fsPath: path.resolve('project with spaces') } }
  const doc = {
    fileName: path.join(folder.uri.fsPath, 'src', 'main.qq'),
    languageId: 'qq', uri: { scheme: 'file' },
    isDirty: true, save() { this.isDirty = false; return true }
  }
  let provider, factory, tracker, launched
  const vscode = {
    workspace: { isTrusted: true, textDocuments: [doc], getWorkspaceFolder: () => folder },
    window: { activeTextEditor: { document: doc, selection: { active: 13 } } },
    debug: {
      registerDebugConfigurationProvider(_type, p) { provider = p },
      registerDebugAdapterDescriptorFactory(_type, f) { factory = f },
      registerDebugAdapterTrackerFactory(_type, f) { tracker = f },
      startDebugging(root, configuration) { launched = { root, configuration } }
    },
    commands: { registerCommand(name, callback) { commands.set(name, callback) } },
    DebugAdapterExecutable: class {
      constructor(command, args, options) { Object.assign(this, { command, args, options }) }
    }
  }
  const module = {}
  load(id => id === 'vscode' ? vscode : require(id), module)
  const extensionPath = path.resolve('installed extension')
  module.exports.activate({ subscriptions: [], extensionPath }, () => 'custom qq')
  return { provider, factory, tracker, vscode, commands, folder, doc, extensionPath, session: () => launched }
}

test('F5 resolves the saved local source and separate arguments with a workspace cwd', async () => {
  const { provider, factory, folder, doc, extensionPath } = fixture()
  const raw = await provider.resolveDebugConfiguration(folder, {})
  const configuration = await provider.resolveDebugConfigurationWithSubstitutedVariables(folder, raw)
  assert.equal(configuration.program, doc.fileName)
  assert.equal(doc.isDirty, false)
  configuration.cwd = path.join(folder.uri.fsPath, 'missing')
  const adapter = factory.createDebugAdapterDescriptor({ configuration, workspaceFolder: folder })
  assert.equal(adapter.command, 'custom qq')
  assert.deepEqual(adapter.args, ['dap', '--adapter', 'auto', '--formatters', extensionPath])
  assert.equal(adapter.options.cwd, folder.uri.fsPath)
  assert.equal(factory.createDebugAdapterDescriptor({ configuration }).options.cwd, path.dirname(doc.fileName))
})

test('dirty save cancellation and workspace trust prevent both commands and F5', async () => {
  const { provider, factory, vscode, commands, folder, doc, session } = fixture()
  doc.save = () => false
  const raw = await provider.resolveDebugConfiguration(folder, {})
  assert.equal(await provider.resolveDebugConfigurationWithSubstitutedVariables(folder, raw), undefined)
  for (const run of commands.values()) await run()
  assert.equal(session(), undefined)
  vscode.workspace.isTrusted = false
  assert.equal(await provider.resolveDebugConfiguration(folder, raw), undefined)
  assert.equal(factory.createDebugAdapterDescriptor({ configuration: raw }), undefined)
  doc.isDirty = false
  for (const run of commands.values()) await run()
  assert.equal(session(), undefined)
})

test('Debug Test uses a declaration location even with escaped test names and duplicate prefixes', async () => {
  const { vscode, commands, doc, session } = fixture()
  vscode.commands.executeCommand = async (id, uri) => {
    assert.equal(id, 'vscode.executeDocumentSymbolProvider')
    assert.equal(uri, doc.uri)
    return [
      { name: 'test "a"', range: { contains: () => false, start: { line: 5 } } },
      { name: 'test "a \\"b\\""', range: { contains: n => n === 13, start: { line: 8 } },
        selectionRange: { start: { line: 10 } } }
    ]
  }
  await commands.get('qq.debugTest')()
  assert.equal(session().configuration.testLine, 11)
  assert.equal(session().configuration.program, doc.fileName)
  doc.uri.scheme = 'qq-read'
  await commands.get('qq.debugFile')()
  assert.equal(session().configuration.testLine, 11)
})

test('Debug Test distinguishes matching declarations on one line after a Unicode prefix', async () => {
  const { vscode, commands, doc, session } = fixture()
  const prefix = 'test "same ☃" {assert(false)}'
  doc.lineAt = () => ({ text: prefix + 'test "same ☃" {assert(true)}' })
  // An inclusive range can end exactly where the next test starts.
  vscode.window.activeTextEditor.selection.active = { line: 3, character: prefix.length }
  let inside = true
  vscode.commands.executeCommand = async () => [0, prefix.length].map(character => ({
    name: 'test "same ☃"', range: { contains: () => inside, start: { line: 3, character } }
  }))
  await commands.get('qq.debugTest')()
  assert.equal(session().configuration.testLine, 4)
  assert.equal(session().configuration.testColumn, Buffer.byteLength(prefix) + 1)
  inside = false
  vscode.window.activeTextEditor.selection.active = { line: 0, character: 0 }
  vscode.window.showQuickPick = async items => {
    assert.deepEqual(items.map(item => item.description), ['Line 4', 'Line 4, column ' + (prefix.length + 1)])
    return items[1]
  }
  await commands.get('qq.debugTest')()
  assert.equal(session().configuration.testColumn, Buffer.byteLength(prefix) + 1)
})

test('a declaration range keeps its column after a string ending in test and a quote', async () => {
  const { vscode, commands, doc, session } = fixture()
  const prefix = 'test "c": s="test "'
  doc.lineAt = () => ({ text: prefix + 'test "d": assert(true)' })
  vscode.window.activeTextEditor.selection.active = { line: 0, character: prefix.length + 6 }
  vscode.commands.executeCommand = async () => [0, prefix.length].map(character => ({
    name: character ? 'test "d"' : 'test "c"',
    range: { contains: () => character > 0, start: { line: 0, character } },
    selectionRange: { start: { line: 0, character: character + 6 } }
  }))
  await commands.get('qq.debugTest')()
  assert.equal(session().configuration.testLine, 1)
  assert.equal(session().configuration.testColumn, prefix.length + 1)
})

test('flat test symbols identify the name but launch needs the keyword byte position', async () => {
  const { vscode, commands, doc, session } = fixture()
  const prefix = 'test "same ☃" {assert(false)}; '
  doc.lineAt = () => ({ text: prefix + 'test  "same ☃" {assert(true)}' })
  vscode.commands.executeCommand = async () => [6, prefix.length + 7].map(character => ({
    name: 'test "same ☃"', location: { range: { contains: () => character > 6, start: { line: 0, character } } }
  }))
  await commands.get('qq.debugTest')()
  assert.equal(session().configuration.testColumn, Buffer.byteLength(prefix) + 1)
})

test('Debug Test respects a cancelled picker and asks for an exact name without symbols', async () => {
  const { vscode, commands, session } = fixture()
  const run = commands.get('qq.debugTest')
  vscode.commands.executeCommand = async () => [0, 1].map(line => ({
    name: 'test "case ' + line + '"', location: { range: { contains: () => false, start: { line } } }
  }))
  vscode.window.showQuickPick = async () => undefined
  await run()
  assert.equal(session(), undefined)
  vscode.window.showQuickPick = async items => items[1]
  await run()
  assert.equal(session().configuration.testLine, 2)
  vscode.commands.executeCommand = async () => []
  vscode.window.showInputBox = async () => 'a \\"quoted\\" name'
  await run()
  assert.equal(session().configuration.test, 'a \\"quoted\\" name')
  assert.equal(session().configuration.testLine, undefined)
})

test('Debug Test keeps the starting cursor when an asynchronous save changes focus', async () => {
  const { vscode, commands, doc, session, provider } = fixture()
  doc.save = async () => {
    const document = { ...doc, fileName: path.resolve('other/main.qq') }
    vscode.window.activeTextEditor = { document, selection: { active: 5 } }
    doc.isDirty = false
    return true
  }
  vscode.commands.executeCommand = async () => [5, 13].map(line => ({
    name: 'test "case ' + line + '"', range: { contains: p => p === line, start: { line } }
  }))
  await commands.get('qq.debugTest')()
  assert.equal(session().configuration.testLine, 14)
  const launch = await provider.resolveDebugConfigurationWithSubstitutedVariables(undefined, session().configuration)
  assert.equal(launch.program, doc.fileName)
  assert.equal(launch.cwd, path.dirname(doc.fileName))
})

test('a stale test location cannot select a different test after the picker opens', async () => {
  const { vscode, commands, doc, session } = fixture()
  const notices = []
  doc.version = 1
  vscode.window.showWarningMessage = message => notices.push(message)
  vscode.commands.executeCommand = async () => [2, 6].map(line => ({
    name: 'test "case ' + line + '"', range: { contains: () => false, start: { line } }
  }))
  vscode.window.showQuickPick = async items => {
    doc.version++
    return items[0]
  }
  await commands.get('qq.debugTest')()
  assert.equal(session(), undefined)
  assert.match(notices[0], /changed/)
})

test('only a compiler usage exit before initialization suggests checking for qq dap', () => {
  const { vscode, tracker } = fixture()
  const notices = []
  vscode.window.showErrorMessage = message => notices.push(message)
  const initialized = tracker.createDebugAdapterTracker()
  initialized.onDidSendMessage({ type: 'response', command: 'initialize', success: false })
  initialized.onExit(2)
  tracker.createDebugAdapterTracker().onExit(1)
  tracker.createDebugAdapterTracker().onExit(0)
  assert.deepEqual(notices, [])
  tracker.createDebugAdapterTracker().onExit(2)
  assert.equal(notices.length, 1)
  assert.match(notices[0], /qq help dap/)
  assert.match(notices[0], /qq\.executablePath/)
})
