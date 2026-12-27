const v = require('vscode')
const { bound, starts } = require('./reader')
const { normalize, sourcePosition } = require('./views')

const sourceOffset = (doc, pos) => doc.offsetAt(pos) - (doc.eol === v.EndOfLine.CRLF ? pos.line : 0)
const sourceWord = site => site.sourceValue ?? site.value
const viewRange = (doc, site) => new v.Range(doc.positionAt(site.at), doc.positionAt(site.at + site.value.length))
const visible = doc => v.window.visibleTextEditors.find(e => e.document === doc)
const select = pos => new v.Range(pos, pos)
// Rendered tokens are ordered. Source tokens can move or repeat in a reading.
function orderedSites(view, from) {
  const list = view.sites
  if (!list?.length) return []
  return from ? list : view.reverse ??= list.slice().sort((a, b) => a.start - b.start)
}

function token(view, from, index) {
  const key = from ? 'at' : 'start'
  const list = orderedSites(view, from)
  const hit = list[bound(list, s => s[key] + (from ? s.value : sourceWord(s)).length > index)]
  if (hit && hit[key] <= index) return hit
}

// Quotes and comment markers stop gaps. Only the caret may sit on a brace.
const punctuation = /^[ \t()[\],.:;=+*<>!?&|%^~-]*$/
function adjacentSites(list, from, text, index, column) {
  const hits = []
  const caret = text[column] ?? ''
  if (caret !== '{' && caret !== '}' && !punctuation.test(caret)) return hits
  const key = from ? 'at' : 'start'
  const split = bound(list, s => s[key] > index)
  const start = index - column
  const left = list[split - 1]?.[key], right = list[split]?.[key]
  if (left >= start) {
    for (let i = split - 1; i >= 0 && list[i][key] === left; i--) {
      const site = list[i]
      const end = left + (from ? site.value : sourceWord(site)).length
      if (end <= index && punctuation.test(text.slice(end - start, column))) hits.push(site)
    }
  }
  if (right < start + text.length && punctuation.test(text.slice(column + 1, right - start))) {
    for (let i = split; i < list.length && list[i][key] === right; i++) hits.push(list[i])
  }
  return hits
}

function displaced(r, source, view, row, origin) {
  const line = r.view.lines[row]
  if (!(line > 0 && line <= source.lineCount) || line === origin + 1) return false
  const text = view.lineAt(row).text
  if (/^[ \t]*(?:#|\/\/) qq \| /.test(text) || text.includes('/* qq */ ')) return false
  const start = view.offsetAt(new v.Position(row, 0))
  const end = start + text.length
  const offsets = r.view.starts ??= starts(r.code)
  const lo = offsets[origin]
  const hi = origin + 1 < offsets.length ? offsets[origin + 1] - 1 : r.code.length
  const sites = r.view.sites
  const first = bound(sites, s => s.at >= start)
  if (!(sites[first]?.at < end)) return false
  if (first && sites[first - 1].at + sites[first - 1].value.length > start) return false
  for (let i = first; i < sites.length && sites[i].at < end; i++) {
    const s = sites[i]
    if (s.start < lo || s.start + sourceWord(s).length > hi || s.at + s.value.length > end) return false
  }
  return true
}

function selectionRow(r, source, view, pos, from, index) {
  const list = orderedSites(r.view, from)
  if (!list.length) return
  const text = (from ? view : source).lineAt(pos.line).text
  const hits = adjacentSites(list, from, text, index, pos.character)
  if (!hits.length) return
  if (from) {
    const origin = sourcePosition(r, hits[0].start).line
    if (displaced(r, source, view, pos.line, origin)) return origin
  } else {
    const row = view.positionAt(hits[0].at).line
    // A source token can be rendered more than once, including on different rows.
    if (hits.every(s => view.positionAt(s.at).line === row) && displaced(r, source, view, row, pos.line)) return row
  }
}

const lineFor = (r, row) => bound(r.view.lines, n => n > row)
function toSource(r, site, row) {
  return site ? sourcePosition(r, site.start) : new v.Position(Math.max(0, (r.view.lines[row] || 1) - 1), 0)
}
function mapped(r, source, view, pos, from = false) {
  const index = from ? view.offsetAt(pos) : sourceOffset(source, pos)
  const site = token(r.view, from, index)
  const row = site ? undefined : selectionRow(r, source, view, pos, from, index)
  const point = row !== undefined ? new v.Position(row, 0)
    : from ? toSource(r, site, pos.line)
    : site ? view.positionAt(site.at) : new v.Position(Math.min(lineFor(r, pos.line), view.lineCount - 1), 0)
  return { site, point: from ? source.validatePosition(point) : point }
}

function matches(r, source, view) {
  if (r.fixed || r.view.paused || view.isDirty || source.isClosed || view.isClosed) return false
  const old = r.snapshot
  if (old?.source === source && old.rev === source.version && old.doc === view && old.version === view.version) return true
  if (normalize(source.getText()) !== r.code || view.getText() !== r.view.text) return false
  r.snapshot = { source, rev: source.version, doc: view, version: view.version }
  return true
}

function connect(views, subs, update, current) {
  const lineMark = v.window.createTextEditorDecorationType({ isWholeLine: true, backgroundColor: new v.ThemeColor('editor.rangeHighlightBackground') })
  const wordMark = v.window.createTextEditorDecorationType({ backgroundColor: new v.ThemeColor('editor.wordHighlightStrongBackground') })
  const requested = new WeakMap()
  let marked
  function clear() {
    if (marked && visible(marked.document) === marked) {
      marked.setDecorations(lineMark, [])
      marked.setDecorations(wordMark, [])
    }
    marked = undefined
  }
  function pair(ed) {
    const p = current()
    if (!p || !ed || ed.document !== p.source && ed.document !== p.view) return
    const from = ed.document === p.view
    const peer = visible(from ? p.source : p.view)
    if (peer && matches(p.r, p.source, p.view)) return { from, peer, source: p.source, view: p.view, r: p.r }
  }
  function follow(ed, move = false) {
    const p = pair(ed)
    if (!p || p.peer !== marked) clear()
    if (!p) return
    const { from, peer, source, view, r } = p
    const { site, point } = mapped(r, source, view, ed.selection.active, from)
    let range = select(point)
    if (site) {
      range = from ? new v.Range(point, sourcePosition(r, site.start + sourceWord(site).length)) : viewRange(view, site)
    }
    peer.setDecorations(lineMark, [range])
    peer.setDecorations(wordMark, site ? [range] : [])
    if (move && !peer.visibleRanges.some(r => r.contains(range))) {
      requested.set(peer, { goal: point.line })
      peer.revealRange(range, v.TextEditorRevealType.InCenterIfOutsideViewport)
    }
    marked = peer
  }
  // Either pane may receive the wheel. A scroll we sent must never drive its sender.
  function scroll({ textEditor: ed, visibleRanges }) {
    if (!visibleRanges.length) return
    const top = visibleRanges[0].start.line
    const pending = requested.get(ed)
    if (pending) {
      // Several reveals can be in flight before VS Code reports the first one.
      if (pending.rows?.delete(top)) {
        if (!pending.rows.size || top === pending.last) requested.delete(ed)
        return
      }
      if (pending.until > Date.now()) return
      requested.delete(ed)
      if (visibleRanges.some(range => range.start.line <= pending.goal && pending.goal <= range.end.line)) return
    }
    const p = pair(ed)
    if (!p || !p.peer.visibleRanges.length) return
    const { from, peer, r } = p
    const other = peer.visibleRanges[0].start.line
    const viewRow = from ? top : other
    const sourceRow = from ? other : top
    if (r.view.lines[viewRow] === sourceRow + 1) return
    const row = from ? r.view.lines[top] - 1 : lineFor(r, top)
    if (!(row >= 0 && row < peer.document.lineCount) || row === other) return
    // VS Code reserves the larger of the sticky header and cursor margins above AtTop.
    const cfg = v.workspace.getConfiguration('editor', peer.document)
    const sticky = cfg.get('stickyScroll.enabled') ? cfg.get('stickyScroll.maxLineCount', 0) : 0
    const margin = Math.max(sticky, cfg.get('cursorSurroundingLines', 0))
    const goal = Math.min(peer.document.lineCount - 1, row + margin)
    const rows = requested.get(peer)?.rows || new Set()
    rows.add(row)
    const until = cfg.get('smoothScrolling') ? Date.now() + 180 : 0
    requested.set(peer, { rows, goal, last: row, until })
    peer.revealRange(select(new v.Position(goal, 0)), v.TextEditorRevealType.AtTop)
  }
  // Active editor changes can precede the removal of a closing pane.
  let paint, moveTo
  function refresh() {
    clearTimeout(paint)
    paint = setTimeout(() => {
      paint = undefined
      const ed = v.window.activeTextEditor
      if (update(ed)) follow(ed, ed === moveTo)
      else clear()
      moveTo = undefined
    }, 32)
  }
  subs.push(lineMark, wordMark, { dispose: () => clearTimeout(paint) },
    v.window.onDidChangeActiveTextEditor(refresh),
    v.window.onDidChangeVisibleTextEditors(() => { views.refresh(); refresh() }),
    v.window.onDidChangeTextEditorSelection(({ textEditor: ed }) => {
      if (ed !== v.window.activeTextEditor) return
      if (paint) moveTo = ed
      else follow(ed, true)
    }),
    v.window.onDidChangeTextEditorVisibleRanges(scroll),
    v.workspace.onDidChangeTextDocument(({ document, contentChanges }) => {
      if (contentChanges.length) views.refresh(document)
      if (document === marked?.document || document === v.window.activeTextEditor?.document) refresh()
    }))
  return refresh
}

function providers(views, subs) {
  // Run qq language features against the same source snapshot that produced this view.
  async function query(doc, pos, cancel, op, includeDeclaration = true) {
    const r = views.get(doc.uri)
    if (!r || r.fixed || r.view.paused) return
    const name = token(r.view, true, doc.offsetAt(pos))
    const symbol = name?.symbol || name?.sourceValue
    if (!symbol && op !== 'DefinitionProvider') return
    const view = r.view, version = doc.version
    const source = await v.workspace.openTextDocument(r.source)
    const revision = source.version
    const stale = () => cancel.isCancellationRequested || doc.isClosed || doc.version !== version ||
      r.view !== view || source.isClosed || source.version !== revision
    if (stale() || !matches(r, source, doc)) return
    const at = toSource(r, name, pos.line)
    if (!symbol) return new v.Location(source.uri, at)
    const execute = method => v.commands.executeCommand('vscode.execute' + method, source.uri, at)
    const hits = await execute(op)
    if (stale()) return
    if (op === 'DefinitionProvider') return hits?.length ? hits : new v.Location(source.uri, at)
    if (!hits?.length) return
    if (op === 'HoverProvider') return new v.Hover(hits.flatMap(h => h.contents), viewRange(doc, name))
    if (op === 'ReferenceProvider') {
      if (includeDeclaration) return hits
      const defs = await execute('DefinitionProvider')
      if (stale()) return
      return hits.filter(h => !defs?.some(d => (d.targetUri || d.uri).toString() === h.uri.toString() &&
        (d.targetSelectionRange || d.range).start.isEqual(h.range.start)))
    }
    const ranges = new Map(hits.map(h => [sourceOffset(source, h.range.start), h]))
    const result = []
    for (const site of view.sites) {
      const match = ranges.get(site.start)
      if (match && sourceWord(site) === sourceWord(name)) {
        result.push(new v.DocumentHighlight(viewRange(doc, site), match.kind))
      }
    }
    return result
  }
  subs.push(
    v.languages.registerDefinitionProvider({ scheme: 'qq-read' }, {
      provideDefinition: (doc, pos, cancel) => query(doc, pos, cancel, 'DefinitionProvider')
    }),
    v.languages.registerHoverProvider({ scheme: 'qq-read' }, {
      provideHover: (doc, pos, cancel) => query(doc, pos, cancel, 'HoverProvider')
    }),
    v.languages.registerReferenceProvider({ scheme: 'qq-read' }, {
      provideReferences: (doc, pos, ctx, cancel) => query(doc, pos, cancel, 'ReferenceProvider', ctx.includeDeclaration)
    }),
    v.languages.registerDocumentHighlightProvider({ scheme: 'qq-read' }, {
      provideDocumentHighlights: (doc, pos, cancel) => query(doc, pos, cancel, 'DocumentHighlights')
    }))
}

module.exports = { mapped, connect, providers, visible, select }
