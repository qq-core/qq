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
    goLiteralDefaults(read, preview)
  }
}

function goLiteralDefaults(read, preview) {
  const source = `pick_uint(n uint, backup bool) uint:
 unsigned =
  if backup: n+6 else: 0
 unsigned
pick_int(n int, backup bool) int:
 signed=if backup: n+6 else: 0
 signed
pick_byte(n byte, backup bool) byte:
 letter=if backup:
  current byte=n
  current
 else: 'x'
 letter
pick_rune(n int, backup bool) int:
 code=if backup: n else: 'x'
 code
pick_late(n uint, primary,backup bool) uint:
 alternate=if primary: 6 elif backup: n else: 0
 alternate
pick_literals(backup bool) byte:
 letters=if backup: 'b' else: 'a'
 letters
`
  const { sites, ...view } = read(source, 3)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, 3), view)
  for (const line of ['unsigned := uint(0)', 'signed := 0', "letter := byte('x')",
    "code := int('x')", 'alternate := uint(0)', "letters := byte('a')"]) {
    assert.ok(view.text.split('\n').includes('\t' + line), view.text)
  }
  const start = source.indexOf('else: 0') + 'else: '.length
  const at = view.text.indexOf('uint(0)') + 'uint('.length
  assert.deepEqual(sites.filter(site => site.start === start).map(site => [site.at, site.value]), [[at, '0']])
  const condition = sites.find(site => site.start === source.indexOf('if backup') + 3)
  assert.equal(view.lines[view.text.slice(0, condition.at).split('\n').length - 1], 3)
  const unresolved = read(`import std/math
pick_import(backup bool):
 fallback=if backup: math.gcd(27,12) else: 0
 fallback
pick_mixed_import(n uint,primary,backup bool) uint:
 external=if primary: n elif backup: math.gcd(27,12) else: 0
 external
pick_widened_float(small f32,large f64,primary,backup bool) f64:
 real=if primary: small elif backup: large else: 0.25
 real
pick_widened_byte(small byte,large uint,primary,backup bool) uint:
 wide=if primary: small elif backup: large else: 0
 wide
pick_large_literal(small byte,primary,backup bool) uint:
 large=if primary: 300 elif backup: small else: 0
 large
pick_shadow<uint>(n uint,backup bool) uint:
 shadow=if backup: n else: 0
 shadow
pick_mixed_literals(backup bool) int:
 mixed=if backup: 'x' else: 0
 mixed
`, 3)
  assert.ok(!unresolved.paused && !unresolved.mixed, unresolved.text)
  assert.match(unresolved.text, /func pick_import\(backup bool\) auto \{\n\tfallback := 0\n/)
  for (const line of ['external := 0', 'real := 0.25', 'wide := 0', 'large := 0', 'shadow := 0', 'mixed := 0']) {
    assert.ok(unresolved.text.split('\n').includes('\t' + line), unresolved.text)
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
