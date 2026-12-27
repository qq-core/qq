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
  let provider, factory, launched
  const vscode = {
    workspace: { isTrusted: true, textDocuments: [doc], getWorkspaceFolder: () => folder },
    window: { activeTextEditor: { document: doc, selection: { active: 13 } } },
    debug: {
      registerDebugConfigurationProvider(_type, p) { provider = p },
      registerDebugAdapterDescriptorFactory(_type, f) { factory = f },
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
  return { provider, factory, vscode, commands, folder, doc, extensionPath, session: () => launched }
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
