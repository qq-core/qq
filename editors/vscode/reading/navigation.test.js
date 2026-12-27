const assert = require('node:assert/strict')
const Module = require('node:module')
const { starts } = require('./reader')

class Position {
  constructor(line, character) {
    Object.assign(this, { line, character })
  }
  translate(line, character) {
    return new Position(this.line + line, this.character + character)
  }
}

class Range {
  constructor(start, end) {
    Object.assign(this, { start, end })
  }
}

const vscode = { Position, Range, ThemeColor: class {}, EndOfLine: { LF: 1, CRLF: 2 } }
function loadNavigation() {
  const modules = ['./navigation', './views'].map(name => require.resolve(name))
  const cached = modules.map(id => require.cache[id])
  const load = Module._load
  Module._load = function (name, ...args) {
    return name === 'vscode' ? vscode : load.call(this, name, ...args)
  }
  try {
    for (const id of modules) delete require.cache[id]
    return require('./navigation')
  } finally {
    Module._load = load
    modules.forEach((id, i) => {
      if (cached[i]) require.cache[id] = cached[i]
      else delete require.cache[id]
    })
  }
}
const { mapped, connect } = loadNavigation()

function document(text) {
  const lines = text.split(/\r?\n/)
  const offsets = starts(text)
  return {
    lineCount: lines.length,
    eol: text.includes('\r\n') ? vscode.EndOfLine.CRLF : vscode.EndOfLine.LF,
    getText: () => text,
    lineAt: row => ({ text: lines[row] }),
    offsetAt: pos => offsets[pos.line] + pos.character,
    positionAt(offset) {
      const row = offsets.findLastIndex(start => start <= offset)
      return new Position(row, offset - offsets[row])
    },
    validatePosition(pos) {
      const row = Math.max(0, Math.min(pos.line, lines.length - 1))
      const column = Math.max(0, Math.min(pos.character, lines[row].length))
      return new Position(row, column)
    }
  }
}

function panes(code, projection, crlf = false) {
  const source = document(crlf ? code.replace(/\n/g, '\r\n') : code)
  const view = document(projection.text)
  const r = { code, view: projection }
  return (from, row, column, dest, destColumn = 0, site) => {
    const actual = mapped(r, source, view, new Position(row, column), from)
    assert.deepEqual(actual, { point: new Position(dest, destColumn), site })
  }
}

function fixture(text = '  render("🌲", value)  # !', lines = [1, 2, 3, 4]) {
  const code = 'header\n  call("🌲",value)\nlater\nend'
  const rendered = 'header\n  helper\nlater\n' + text
  const sites = [
    { start: code.indexOf('call'), at: rendered.indexOf('render'), value: 'render', sourceValue: 'call' },
    { start: code.indexOf('"🌲"'), at: rendered.indexOf('"🌲"'), value: '"🌲"' },
    { start: code.indexOf('value'), at: rendered.indexOf('value'), value: 'value' }
  ].filter(s => s.at >= 0)
  return { code, projection: { text: rendered, lines, sites } }
}

module.exports = function checkNavigation(read, test = (_, check) => check()) {
  if (read) test('the Python callback call follows its source row', () => {
    const code = `_apply(n uint,f Fn(uint) uint) uint: f(n)
main() int:
 result=_apply(2,|x uint| {
  next=x+1
  next
 })
 (result-3) as int
`
    const projection = read(code, 1)
    assert.ok(!projection.paused && !projection.mixed, projection.text)
    const origin = code.split('\n')
    const rendered = projection.text.split('\n')
    const sourceRow = origin.findIndex(line => line.includes('result=_apply('))
    const viewRow = rendered.findIndex(line => line.includes('result = _apply('))
    assert.ok(sourceRow >= 0 && viewRow >= 0, projection.text)
    for (const crlf of [false, true]) {
      const check = panes(code, projection, crlf)
      check(true, viewRow, rendered[viewRow].indexOf('('), sourceRow)
      check(false, sourceRow, origin[sourceRow].indexOf('('), viewRow)
    }
  })

  if (read) test('both panes highlight the full span of a multiline raw literal', () => {
    const code = 'message() str: r"start 🌲\nreader end"\n'
    for (const style of [1, 2, 3]) {
      const projection = read(code, style)
      assert.ok(!projection.paused && !projection.mixed, projection.text)
      const literal = projection.sites.find(s => s.sourceValue === 'r"start 🌲\nreader end"')
      assert.ok(literal, projection.text)
      for (const crlf of [false, true]) {
        const source = document(crlf ? code.replace(/\n/g, '\r\n') : code)
        const view = document(projection.text)
        const r = { code, view: projection }
        const subscription = () => ({ dispose() {} })
        const marks = new Map()
        let fire
        const editor = (doc, active) => ({
          document: doc, selection: { active }, visibleRanges: [{ contains: () => true }],
          setDecorations: (kind, ranges) => { if (!kind.isWholeLine) marks.set(doc, ranges) }
        })
        const srcEditor = editor(source, new Position(1, 4))
        const viewEditor = editor(view, view.positionAt(literal.at + literal.value.indexOf('end')))
        vscode.window = {
          visibleTextEditors: [srcEditor, viewEditor], activeTextEditor: viewEditor,
          createTextEditorDecorationType: opts => opts,
          onDidChangeActiveTextEditor: subscription, onDidChangeVisibleTextEditors: subscription,
          onDidChangeTextEditorVisibleRanges: subscription,
          onDidChangeTextEditorSelection: cb => { fire = cb; return subscription() }
        }
        vscode.workspace = { onDidChangeTextDocument: subscription }
        try {
          connect({}, [], () => true, () => ({ source, view, r }))
          fire({ textEditor: viewEditor })
          assert.deepEqual(marks.get(source), [new Range(new Position(0, 15), new Position(1, 11))])
          vscode.window.activeTextEditor = srcEditor
          fire({ textEditor: srcEditor })
          assert.deepEqual(marks.get(view), [new Range(view.positionAt(literal.at),
            view.positionAt(literal.at + literal.value.length))])
        } finally {
          delete vscode.window
          delete vscode.workspace
        }
      }
    }
  })

  test('a punctuation gap follows agreeing token origins in both directions', () => {
    const { code, projection } = fixture()
    const line = projection.text.split('\n')[3]
    const original = code.split('\n')[1]
    for (const crlf of [false, true]) {
      const check = panes(code, projection, crlf)
      for (const character of ['(', ',', ')']) {
        check(true, 3, line.indexOf(character), 1)
        check(false, 1, original.indexOf(character), 3)
      }
      check(true, 3, 0, 1)
      check(false, 1, 0, 3)
      check(true, 3, line.indexOf('value') - 1, 1)
      const [call, tree, value] = projection.sites
      check(true, 3, 5, 1, 2, call)
      check(false, 1, 3, 3, 2, call)
      check(true, 3, line.indexOf('🌲') + 1, 1, original.indexOf('"'), tree)
      check(false, 1, original.indexOf('value') + 1, 3, line.indexOf('value'), value)
    }
  })

  test('a generated name and a comment stop links across their punctuation', () => {
    const { code, projection } = fixture('  render("🌲", value, move(task))  # !')
    const check = panes(code, projection)
    const line = projection.text.split('\n')[3]
    check(true, 3, line.indexOf('move'), 3)
    check(true, 3, line.indexOf('(task'), 3)
    check(true, 3, line.indexOf('))'), 3)
    check(true, 3, line.indexOf('#'), 3)
    check(true, 3, line.indexOf('!'), 3)
    const comment = fixture('  render("🌲", value)  // !')
    panes(comment.code, comment.projection)(true, 3, comment.projection.text.split('\n')[3].indexOf('//'), 3)
    const block = fixture('  render("🌲", value)  /* ! */')
    panes(block.code, block.projection)(true, 3, block.projection.text.split('\n')[3].indexOf('!'), 3)
  })

  test('interpolation braces block gaps in literal text while control braces remain selectable', () => {
    const code = 'header\n  if f"{demo}{{}}!!!".len>0:\nlater\nend'
    for (const row of ['    if len(f"{demo}{{}}!!!") > 0:', '  if (`${demo}{}!!!`.length > 0) {']) {
      const text = 'header\n  helper\nlater\n' + row
      const sites = ['demo', '0'].map(value => ({ value, at: text.indexOf(value), start: code.indexOf(value) }))
      const check = panes(code, { text, lines: [1, 2, 3, 4], sites })
      for (let i = 0; i < 3; i++) {
        check(true, 3, row.indexOf('!!!') + i, 3)
        check(false, 1, code.split('\n')[1].indexOf('!!!') + i, 1)
      }
    }
    const control = 'header\n  if demo:\nlater\nend'
    for (const row of ['  if (demo) {', '  if demo {']) {
      const text = 'header\n  helper\nlater\n' + row
      const sites = [{ value: 'demo', at: text.indexOf('demo'), start: control.indexOf('demo') }]
      panes(control, { text, lines: [1, 2, 3, 4], sites })(true, 3, row.indexOf('{'), 1)
    }
  })

  test('mixed or repeated origins leave the coarse map in place', () => {
    const { code, projection } = fixture()
    projection.sites[2].start = code.indexOf('later')
    panes(code, projection)(true, 3, 8, 3)
    panes(code, projection)(false, 1, 6, 1)
    const repeated = fixture('  render("🌲", value)')
    const [call] = repeated.projection.sites
    repeated.projection.sites.unshift({ ...call, at: repeated.projection.text.indexOf('helper'), value: 'helper' })
    const check = panes(repeated.code, repeated.projection)
    check(false, 1, 6, 1)
    check(false, 1, 3, 1, 2, repeated.projection.sites[0])
    const split = fixture('  render("🌲",\n  value)', [1, 2, 3, 4, 4])
    const gap = split.code.split('\n')[1].indexOf(',')
    panes(split.code, split.projection)(false, 1, gap, 1)
  })

  test('raw, unmapped, and metadata-free rows retain the row map', () => {
    for (const marker of ['# qq | ', '// qq | ', '/* qq */ ']) {
      const { code, projection } = fixture(marker + '  render("🌲", value)')
      const check = panes(code, projection)
      check(true, 3, marker.length + 8, 3)
      check(true, 3, marker.length + 2, 1, 2, projection.sites[0])
      check(false, 1, 6, 1)
    }
    const { code, projection } = fixture(undefined, [1, 2, 3, 0])
    panes(code, projection)(true, 3, 8, 0)
    for (const sites of [undefined, []]) {
      const fallback = fixture()
      const check = panes(fallback.code, { ...fallback.projection, sites })
      check(true, 3, 8, 3)
      check(false, 1, 6, 1)
    }
  })
}

if (require.main === module) module.exports(undefined, require('node:test').test)
