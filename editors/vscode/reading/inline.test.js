const assert = require('node:assert/strict')

module.exports = function checkInline(read, preview, style) {
  checkAssignmentLinks(read, preview, style)
  const scoped = `probe(base,extra,bias uint) uint:
 value=trust { // header
  // operand
  trust { base+1 // inside }
  }+extra // middle
 }+bias // tail
 value
`
  const { sites: tokens, ...rows } = read(scoped, style)
  assert.ok(!rows.paused && !rows.mixed, rows.text)
  assert.deepEqual(preview(scoped, style), rows)
  const lines = rows.text.split('\n')
  for (const [i, marker] of ['header', 'operand', 'inside', 'middle', 'tail'].entries()) {
    const row = lines.findIndex(line => line.includes(marker))
    assert.equal(rows.lines[row], i + 2, rows.text)
  }
  for (const name of ['base', 'extra', 'bias', 'value']) {
    const token = tokens.find(t => t.start === scoped.lastIndexOf(name))
    assert.equal(token?.value, name)
    const row = rows.text.slice(0, token.at).split('\n').length - 1
    assert.equal(rows.lines[row], scoped.slice(0, token.start).split('\n').length, rows.text)
  }
  assert.ok(lines.some(line => line.includes(style === 1 ? 'base + 1  # inside' : 'base + 1, // inside')), rows.text)

  // The same file can use the prelude Vec or a wildcard import with by-value callbacks.
  const fragment = '|a, b| str.cmp(a.name, b.name)'
  const source = `import other.*
struct Item: name str
_sort(v *Vec<Item>) uses io:
 puts("🦦")
 v.sort_by(${fragment})
 puts("done")
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused, view.text)
  assert.deepEqual(preview(source, style), view)
  assert.equal(view.mixed, style === 3, view.text)
  assert.equal(view.lines.length, view.text.split('\n').length)
  assert.doesNotMatch(view.text, /qq \| /)
  if (style !== 3) return
  assert.ok(view.text.includes('v.sort_by(/* qq */ ' + fragment + ')'), view.text)
  assert.match(view.text, /func _sort\(v \*Vec\[Item\]\)/)
  assert.match(view.text, /\/\/ uses io/)
  const from = source.indexOf(fragment), to = view.text.indexOf(fragment)
  for (const m of fragment.matchAll(/\w+/g)) {
    const hit = sites.find(s => s.start === from + m.index)
    assert.ok(hit?.symbol && hit.value === m[0], m[0])
    assert.equal(hit.at, to + m.index)
    assert.equal(view.lines[view.text.slice(0, hit.at).split('\n').length - 1], 5)
  }
  assert.ok(sites.some(s => s.start === source.lastIndexOf('puts') && s.at === view.text.lastIndexOf('puts')))
  const literal = read('_label() str: "/* qq */ |x| next(x)"\n', style)
  assert.equal(literal.mixed, false)
  const known = read(source.replace('import other.*', 'import std/vec').replace('*Vec', '*vec.Vec'), style)
  assert.ok(!known.mixed && known.text.includes('/* readonly */ *Item'), known.text)
  for (const unknown of ['|a,b| { str.cmp(a.name,b.name) }', '|a,b| (str.cmp(a.name,b.name))']) {
    const block = read(source.replace(fragment, unknown), style)
    assert.ok(block.mixed && block.text.includes('// qq |  v.sort_by(' + unknown + ')'), block.text)
  }
}

function checkAssignmentLinks(read, preview, style) {
  const fixture = `// 🐈 Keep the inline field link on the source assignment
struct Cfg: d uint
field(use cfg *Cfg,far bool) uint:
 d=if far:
  11
 else:
  22
 d
inline(use cfg *Cfg,near bool) uint:
 d=if near: 33
 else: 44
 d
choose(ok bool,first,second uint) uint:
 chosen=if ok:
  first
 else:
  second
 chosen
by_key(key,first,second uint) uint:
 matched=match key:
  0: first
  _: second
 matched
nested(first,second bool,a,b,c uint) uint:
 selected=if first:
  if second:
   a
  else:
   b
 else:
  c
 selected
existing(ok bool,first,second uint) uint:
 prior uint=1
 prior=if ok:
  first
 else:
  second
 prior
indexed(items []uint,i uint,ok bool) uint:
 items[i]=if ok:
  7
 else:
  8
 items[i]
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    const row = (s, at) => s.slice(0, at).split('\n').length
    const declaration = Number(style !== 1)
    const targets = [
      ['d=if far', 0], ['d=if near', 1], ['chosen=', declaration],
      ['matched=', declaration], ['selected=', declaration], ['prior=if', 0], ['items[i]=', 0]
    ]
    for (const [name, count] of targets) {
      const from = source.indexOf(name)
      const hits = sites.filter(s => s.start === from || name === 'items[i]=' && s.start === from + 6)
      assert.equal(hits.length, count, name)
      for (const s of hits) assert.equal(view.lines[row(view.text, s.at) - 1], row(source, s.start), name)
    }
    const shown = view.text.split('\n')
    for (const s of sites) {
      const line = shown[row(view.text, s.at) - 1]
      assert.ok(s.value !== 'cfg' || !line.includes('cfg.d ='), line)
    }
    for (const token of ['33', '44', 'chosen', 'matched', 'selected', 'prior']) {
      const from = source.lastIndexOf(token)
      const hit = sites.find(s => s.start === from)
      assert.ok(hit, token)
      assert.equal(view.lines[row(view.text, hit.at) - 1], row(source, from), token)
    }
  }

  if (style === 3) {
    const source = `import std/regex
pick(fixed bool,pattern str) uint:
 re=if fixed: regex.Regex{} else: regex.compile(pattern) !_: return 2
 re.pfx_len
`
    const view = read(source, style)
    const at = view.text.indexOf('var re regex.Regex')
    assert.ok(at >= 0, view.text)
    const from = source.indexOf('regex.Regex')
    assert.ok(view.sites.some(s => s.start === from && s.at === at + 'var re '.length), view.text)
  }
}
