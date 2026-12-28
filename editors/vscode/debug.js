const path = require('node:path')
const vscode = require('vscode')

function activeSource() {
  const doc = vscode.window.activeTextEditor?.document
  if (doc?.languageId === 'qq' && doc.uri.scheme === 'file') return doc
}

function launch(doc) {
  return { type: 'qq', request: 'launch', name: 'Debug ' + path.basename(doc.fileName), program: doc.fileName }
}

async function testAtCursor(doc, cursor) {
  // The language server knows where each declaration ends, including multiline tests.
  const symbols = await vscode.commands.executeCommand('vscode.executeDocumentSymbolProvider', doc.uri)
  const tests = (symbols ?? []).filter(symbol => symbol.name.startsWith('test "'))
    .map(symbol => {
      // DocumentSymbol.range includes attached documentation. selectionRange starts on the declaration.
      const range = symbol.range ?? symbol.location.range
      const start = (symbol.selectionRange ?? range).start
      const line = start.line + 1
      // Flat symbols can point inside the quotes. The compiler expects the keyword.
      const declaration = symbol.range?.start
      const atKeyword = declaration?.line === start.line
      let offset = atKeyword ? declaration.character : start.character
      if (!atKeyword && offset) {
        const before = doc.lineAt(start.line).text.slice(0, offset)
        offset = /\btest[ \t]*"$/.exec(before)?.index ?? offset
      }
      const description = offset ? `Line ${line}, column ${offset + 1}` : `Line ${line}`
      return { label: symbol.name, description, range, line, offset }
    })
  // Range.contains includes the end, which can be the next declaration.
  const current = tests.find(test => test.line === cursor.line + 1 && test.offset === cursor.character)
    ?? tests.find(test => test.range.contains(cursor))
  const selected = current ?? (tests.length === 1 ? tests[0] : undefined)
  if (tests.length) {
    const test = selected ?? await vscode.window.showQuickPick(tests, { placeHolder: 'Choose a test to debug' })
    if (!test) return
    const target = { name: 'Debug ' + test.label, testLine: test.line }
    if (tests.some(other => other !== test && other.line === test.line)) {
      // VS Code positions count UTF-16 units. The compiler counts bytes
      // from the start of the line to the test keyword, starting at one.
      const row = test.line - 1
      const prefix = doc.lineAt(row).text.slice(0, test.offset)
      target.testColumn = Buffer.byteLength(prefix) + 1
    }
    return target
  }
  // An exact test name also works before the language server has started.
  const test = await vscode.window.showInputBox({ prompt: 'Test name without quotes' })
  if (test !== undefined) return { name: 'Debug ' + test, test }
}

async function start(test) {
  const editor = vscode.window.activeTextEditor
  const doc = activeSource()
  if (!vscode.workspace.isTrusted || !doc || (doc.isDirty && !await doc.save())) return
  const config = launch(doc)
  if (test) {
    const version = doc.version
    const selection = await testAtCursor(doc, editor.selection.active)
    if (!selection) return
    if (doc.isClosed || doc.version !== version) {
      vscode.window.showWarningMessage('The file changed. Run qq: Debug Test again to select the test.')
      return
    }
    Object.assign(config, selection)
  }
  return vscode.debug.startDebugging(vscode.workspace.getWorkspaceFolder(doc.uri), config)
}

const provider = {
  async resolveDebugConfiguration(_folder, config) {
    if (!vscode.workspace.isTrusted) return
    if (config.type && config.request !== 'launch') return
    if (config.program) return config
    const doc = activeSource()
    if (!doc) {
      vscode.window.showErrorMessage('Open a qq file or set program in launch.json.')
      return
    }
    return { ...launch(doc), ...config }
  },

  async resolveDebugConfigurationWithSubstitutedVariables(folder, config) {
    if (!vscode.workspace.isTrusted) return
    const { program, args, cwd, adapter } = config
    if (typeof program !== 'string' || !program.endsWith('.qq') ||
        (cwd !== undefined && typeof cwd !== 'string') ||
        (args !== undefined && (!Array.isArray(args) || args.some(a => typeof a !== 'string'))) ||
        (adapter !== undefined && !['auto', 'lldb', 'gdb'].includes(adapter))) {
      vscode.window.showErrorMessage('Check the qq program, cwd, args and adapter in launch.json.')
      return
    }
    const docPath = path.isAbsolute(program) ? program : activeSource()?.fileName
    const root = folder?.uri.fsPath ?? (docPath && path.dirname(docPath))
    if (!root) {
      vscode.window.showErrorMessage('Use an absolute path when debugging without a workspace.')
      return
    }
    const source = path.resolve(root, program)
    const doc = vscode.workspace.textDocuments.find(d => d.uri.scheme === 'file' && d.fileName === source)
    if (doc?.isDirty && !await doc.save()) return
    return { ...config, program: source, cwd: path.resolve(root, cwd || '.') }
  }
}

function activate(context, executable) {
  const factory = {
    createDebugAdapterTracker() {
      // An older compiler exits with a CLI usage error before it can speak DAP.
      // A server that answered initialize already supplied its own diagnostic.
      let answered = false
      return {
        onDidSendMessage(message) {
          if (message.type === 'response' && message.command === 'initialize') answered = true
        },
        onExit(code) {
          if (!answered && code === 2) {
            vscode.window.showErrorMessage('Check qq.executablePath and run qq help dap to verify debugger support.')
          }
        }
      }
    },
    createDebugAdapterDescriptor(session) {
      if (!vscode.workspace.isTrusted) return
      const { adapter = 'auto', program } = session.configuration
      // Let qq diagnose an invalid launch cwd after the adapter starts.
      const cwd = session.workspaceFolder?.uri.fsPath ?? path.dirname(program)
      // The compiler owns the build, temporary executable and native debugger lifetime.
      return new vscode.DebugAdapterExecutable(executable(), [
        'dap', '--adapter', adapter, '--formatters', context.extensionPath
      ], { cwd })
    }
  }
  context.subscriptions.push(
    vscode.debug.registerDebugConfigurationProvider('qq', provider),
    vscode.debug.registerDebugAdapterDescriptorFactory('qq', factory),
    vscode.debug.registerDebugAdapterTrackerFactory('qq', factory),
    vscode.commands.registerCommand('qq.debugFile', () => start(false)),
    vscode.commands.registerCommand('qq.debugTest', () => start(true))
  )
}

module.exports = { activate }
