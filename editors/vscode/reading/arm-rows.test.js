const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
  assignmentHeaders(read, preview, style)
  const source = `choose(x uint) uint:
 if x==0: return 6 // first
 // second 🍃

 elif x==1: return 7 // active
 // third
 elif x==2 {}
 elif x==3: return 8
 elif x==4 {}
 // last
 else: return 9
 10
values(x uint) (uint,uint)!bad:
 if x==0: fail bad
 (x,x+1)
score(x uint) uint:
 a,b=values(x) catch {
  bad: (1,2)
  // fallback
  _: (3,4)
 }
 a+b
bind(ok bool,val ?uint) uint:
 if ok: return 8
 // guard
 elif item=val: return item
 // absent
 else: return 4
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  const rows = view.text.split('\n')
  for (const note of ['first', 'second 🍃', 'active', 'third', 'last', 'guard', 'absent', 'fallback']) {
    const i = rows.findIndex(line => line.includes(note))
    assert.equal(view.lines[i], source.slice(0, source.indexOf(note)).split('\n').length, note)
  }
  const handlers = `fetch(n uint) uint!bad|early|late:
 if n==0: fail bad
 if n==1: fail early
 if n==2: fail late
 n
recover(n uint) uint:
 value=fetch(n) catch {
  bad: { // empty
   21
  }
  early | late: { // bounds
   42
  }
 }
 value
ignore(n uint) uint:
 _=fetch(n) catch {
  bad: { // discard
   return 1
  }
  _: return 9
 }
 7
length(n uint) uint:
 x=fetch(n) catch {
  _ as reason: return reason.len
 }
 x
both(n uint) (uint,uint)!bad:
 if n==0: fail bad
 (n,n+1)
total(n uint) uint:
 a,b=both(n) catch {
  bad: { // first pair
   (1,2)
  }
 }
 a+b
`
  const { sites: links, ...result } = read(handlers, style)
  assert.ok(!result.paused && !result.mixed, result.text)
  assert.deepEqual(preview(handlers, style), result)
  const tags = ['bad: { // empty', 'early |', 'late: {', 'bad: { // discard', 'bad: { // first']
  for (const token of [...tags, 'reason:', 'a,b=both', '21', '42', '1,2']) {
    const start = handlers.indexOf(token)
    const hits = links.filter(s => s.start === start)
    assert.equal(hits.length, 1, token + result.text)
    const row = result.text.slice(0, hits[0].at).split('\n').length - 1
    assert.equal(result.lines[row], handlers.slice(0, start).split('\n').length, token)
  }
  assert.equal(rows[view.lines.indexOf(4)], '')
  const aligned = new Set()
  for (const { start, at, value } of sites) {
    assert.equal(view.text.slice(at, at + value.length), value)
    const row = view.text.slice(0, at).split('\n').length - 1
    if (view.lines[row] === source.slice(0, start).split('\n').length) aligned.add(start)
  }
  // A quoted error tag retains its own link to the failure.
  const failure = source.indexOf('fail bad') + 'fail '.length
  const hits = sites.filter(s => s.start === failure)
  assert.equal(hits.length, 1, view.text)
  assert.ok(hits[0].symbol && hits[0].value === 'bad')
  const form = ['raise bad', 'throw { tag: "bad"', 'errors.New("bad")'][style - 1]
  assert.equal(hits[0].at, view.text.indexOf(form) + form.indexOf('bad'))
  // Tuple assignments can render the same source names in several branches.
  for (const site of sites) assert.ok(aligned.has(site.start), site.value)
  for (const token of ['x==1', 'x==2', 'x==3', '3,4', 'item=val']) {
    assert.ok(aligned.has(source.indexOf(token)), token)
  }
  if (style === 2) assert.match(view.text, /else if \(x === 4\) \{\}\s+\/\/ last\s+else \{/)
  if (style === 3) {
    assert.match(view.text, /} else if x == 1/)
    assert.match(view.text, /} else if err != nil/)
    assert.match(view.text, /} else if [^\n]*\bval\b/)
  }
}

function assignmentHeaders(read, preview, style) {
  const fixture = `choose(n uint,take,quick,backup bool) uint:
 value =
  if take: n+1 else: n+2
 baseline=if quick {
  n+3
 } else {
  n+4
 }
 value = // assignment note
  // before header 🍃

  match n:
   1 => baseline
   _ => n+5
 fallback = // default note
  if backup:
   n>1
  else:
   false
 if fallback: return value+6
 value
`
  const lineAt = (text, offset) => text.slice(0, offset).split('\n').length
  const header = /^\s*(?:if|match|switch)\b/
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    const rows = view.text.split('\n')
    for (const [label, token] of [['if take:', 'take'], ['if quick {', 'quick'],
      ['match n:', 'n'], ['if backup:', 'backup']]) {
      const start = source.indexOf(label) + label.indexOf(token)
      const site = sites.find(s => s.start === start && s.value === token)
      assert.ok(site?.symbol, label)
      const row = lineAt(view.text, site.at) - 1
      const authored = lineAt(source, start)
      assert.match(rows[row], header, label)
      assert.equal(view.lines[row], authored, label)
      if (!label.startsWith('if quick')) assert.equal(view.lines.indexOf(authored), row, label)
    }
    for (const note of ['assignment note', 'before header 🍃', 'default note']) {
      const row = rows.findIndex(line => line.includes(note))
      assert.equal(view.lines[row], lineAt(source, source.indexOf(note)), note)
      assert.doesNotMatch(rows[row], header)
      assert.equal(view.text.split(note).length, 2, note)
    }
    const match = view.lines.indexOf(lineAt(source, source.indexOf('match n:')))
    assert.equal(rows[match - 1], '')
    const first = lineAt(source, source.indexOf('value ='))
    const declaration = view.lines.indexOf(first)
    if (style === 1) assert.equal(declaration, -1)
    else assert.match(rows[declaration], /^\s*(?:let|var) value\b/)
    const fallback = rows.find(line => line.includes('default note'))
    assert.match(fallback, style === 1 ? /^\s*# default note$/ : style === 2
      ? /^\s*let fallback \/\/ default note$/ : /^\s*fallback := false \/\/ default note$/)
  }
}
