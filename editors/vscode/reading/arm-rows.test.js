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
  if (style === 2) jsIndexedChoices(read, preview)
  if (style === 3) {
    assert.match(view.text, /} else if x == 1/)
    assert.match(view.text, /} else if err != nil/)
    assert.match(view.text, /} else if [^\n]*\bval\b/)
    goLiteralDefaults(read, preview)
  }
}

function jsIndexedChoices(read, preview) {
  const fixture = `mut cursor uint=0
choose(found bool) ?uint uses state:
 cursor=1
 if found: return 7
 none
probe(found bool) (uint,uint) uses state:
 cursor=0
 slots uint[2]
 slots[cursor]=if value=choose(found): value else: 5 // Destination first 🪴
 (slots[0],slots[1])
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  const save = /const (qq_array\d+_*) = slots\n\s+const (qq_index\d+_*) = cursor/
  const bounds = /if \((qq_index\d+_*) < 0 \|\| \1 >= (qq_array\d+_*)\.length\) throw new RangeError/
  const optional = /const (qq_value\d+_*) = choose\(\s*found\s*,?\s*\)/
  const branch = /if \((qq_value\d+_*) !== null\) \{\s*const value = \1/
  const store = /(qq_array\d+_*)\[(qq_index\d+_*)\] = (value|5)/g
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, 2)
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, 2), view)
    const captured = view.text.match(save)
    const checked = view.text.match(bounds)
    const evaluated = view.text.match(optional)
    const present = view.text.match(branch)
    const assigned = [...view.text.matchAll(store)]
    assert.ok(captured && checked && evaluated && present, view.text)
    assert.deepEqual(captured.slice(1), [checked[2], checked[1]])
    assert.equal(evaluated[1], present[1])
    assert.deepEqual(assigned.map(m => m.slice(1)), [
      [...captured.slice(1), 'value'],
      [...captured.slice(1), '5'],
    ])
    assert.ok(captured.index < checked.index && checked.index < evaluated.index, view.text)
    assert.ok(evaluated.index < present.index && present.index < assigned[0].index, view.text)
    const start = source.indexOf('slots[cursor]')
    for (const token of ['slots', 'cursor', 'value=', 'choose(found)', ': 5']) {
      const offset = source.indexOf(token, start) + (token === ': 5' ? 2 : 0)
      const site = sites.find(s => s.start === offset)
      assert.ok(site, token + view.text)
      assert.equal(view.lines[row(view.text, site.at) - 1], row(source, site.start), token)
    }
    assert.equal(view.lines[row(view.text, view.text.indexOf('Destination first')) - 1], row(source, start))
  }
  const method = `import std/str
struct Query: key byte[4]
Query.scan(data str) uint:
 offsets uint[2]
 offsets[0]=if off=str.find(data[1..],key[..2] as str): 1+off else: data.len
 offsets[0]
`
  const { sites, ...projected } = read(method, 2)
  assert.ok(!projected.mixed && !projected.paused, projected.text)
  assert.deepEqual(preview(method, 2), projected)
  assert.match(projected.text, /throw new RangeError[\s\S]*?str\.find\(/)
  assert.ok(sites.some(s => s.start === method.indexOf('key[..2]')), projected.text)
  const mention = read(fixture.replace('Destination first', 'RangeError is raised for a bad index'), 2)
  assert.ok(!mention.mixed && !mention.paused, mention.text)
  assert.match(mention.text, /throw new RangeError/)
  const beforeReturn = text => fixture.replace(' (slots[0],slots[1])', text + '\n (slots[0],slots[1])')
  for (const source of [
    fixture + '\nRangeError() uint: 1\n',
    beforeReturn(' RangeError=1'),
    beforeReturn(' RangeError uint=1'),
    beforeReturn(' RangeError,unused=(1,2)'),
  ]) {
    const { sites, ...view } = read(source, 2)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, 2), view)
    assert.match(view.text, /throw new globalThis\.RangeError/)
  }
  const guarded = read(beforeReturn(' RangeError=1\n globalThis=2'), 2)
  assert.ok(guarded.mixed && !guarded.paused, guarded.text)
  assert.match(guarded.text, /\/\/ qq \|  slots\[cursor\]=if/)
  assert.doesNotMatch(guarded.text, /throw new (?:globalThis\.)?RangeError/)
  const unqualified = read(beforeReturn(' globalThis=2'), 2)
  assert.ok(!unqualified.mixed && !unqualified.paused, unqualified.text)
  assert.match(unqualified.text, /throw new RangeError/)

  const laterBindings = [
    [' let RangeError=choose(found) else: return (0,0)', true],
    [' if RangeError=choose(found): return (RangeError,0)', true],
    [' if !found: return (0,0)\n elif RangeError=choose(found): return (RangeError,0)', true],
    [' RangeError=1\n if globalThis=choose(found): return (globalThis,0)', false],
  ]
  for (const [later, qualified] of laterBindings) for (const eol of ['\n', '\r\n']) {
    const source = beforeReturn(later).replaceAll('\n', eol)
    const { sites, ...view } = read(source, 2)
    assert.ok(!view.paused, view.text)
    assert.equal(!!view.mixed, !qualified, view.text)
    assert.deepEqual(preview(source, 2), view)
    if (qualified) assert.match(view.text, /throw new globalThis\.RangeError/)
    else assert.doesNotMatch(view.text, /throw new (?:globalThis\.)?RangeError/)
    const start = source.indexOf('slots[cursor]')
    const token = sites.find(site => site.start === start)
    assert.ok(token, view.text)
    assert.equal(view.lines[row(view.text, token.at) - 1], row(source, start))
  }

  jsIndexedChoiceRows(read, preview, fixture)
  jsIndexedChoiceLiterals(read, preview)
  jsIndexedChoiceTypes(read, preview, fixture)
  jsIndexedChoiceHelpers(read, preview, fixture)
}

function jsIndexedChoiceTypes(read, preview, fixture) {
  const lookup = `import std/str
probe(input str) bool:
 flags bool[1]=[false]
 flags[0]=if off=str.find(input,"x"): off/2==0 else: false
 flags[0]
`
  const cases = [
    [fixture.replace('slots uint[2]', 'slots uint[2]=[0,0]'), /const (?:qq_array)\d+ = slots/],
    [lookup, /Math\.trunc\(off \/ 2\) === 0/],
    [fixture.replace('slots uint[2]', 'slots=[0,0]')],
    [lookup.replace('probe(input', 'probe<uint>(input')],
    [lookup.replace(' flags bool', ' uint=4\n flags bool')],
    [lookup.replace('std/str', 'demo/str')],
  ]
  for (const [source, assignment] of cases) {
    const { sites, ...view } = read(source, 2)
    assert.ok(!view.paused, view.text)
    assert.equal(!!view.mixed, !assignment, view.text)
    assert.deepEqual(preview(source, 2), view)
    if (assignment) assert.match(view.text, assignment)
    else assert.match(view.text, /qq \|.*(?:flags\[0\]|slots\[cursor\])=if/)
    const offset = source.search(/(?:flags\[0\]|slots\[cursor\])=if/)
    const link = sites.find(site => site.start === offset)
    assert.ok(link, view.text)
    const row = (value, position) => value.slice(0, position).split('\n').length
    assert.equal(view.lines[row(view.text, link.at) - 1], row(source, offset))
  }
}

function jsIndexedChoiceHelpers(read, preview, fixture) {
  const options = [
    ['view', 'slots[..][1]+view'],
    ['bitnot', '~bitnot'],
    ['onError', 'rescue() catch { _: onError }'],
  ]
  for (const [name, result] of options) {
    const source = fixture.replace('if value=choose(found): value else:', `if ${name}=choose(found): ${result} else:`) +
      '\nrescue() uint ! : 1\n'
    const { sites, ...view } = read(source, 2)
    assert.ok(view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, 2), view)
    assert.match(view.text, /qq \|.*slots\[cursor\]=if/)
    assert.doesNotMatch(view.text, /throw new (?:globalThis\.)?RangeError/)
    const offset = source.indexOf(name + '=choose')
    assert.ok(sites.some(site => site.start === offset), view.text)
  }
  const exits = [
    ['require_some', 'other ?? fail missing', ' uint!missing', 'slots[0]'],
    ['unwrap_or_return', 'other ?? return', ' uses io', 'print_u(slots[0])'],
  ]
  for (const [name, fallback, signature, tail] of exits) {
    const fixture = `shadow(input,other ?uint)${signature}:
 slots uint[1]=[0]
 slots[0]=if ${name}=input: ${name}+(${fallback}) else: 5
 ${tail}
`
    for (const eol of ['\n', '\r\n']) {
      const source = fixture.replaceAll('\n', eol)
      const { sites, ...view } = read(source, 2)
      assert.ok(view.mixed && !view.paused, view.text)
      assert.deepEqual(preview(source, 2), view)
      assert.ok(view.text.includes(`slots[0]=if ${name}=input`), view.text)
      assert.ok(sites.some(site => site.start === source.indexOf(`${name}=input`)), view.text)
    }
  }
}

function jsIndexedChoiceRows(read, preview, fixture) {
  for (const choice of [
    'slots[cursor]=if value=choose(found):\n  value // present 🪴\n else: // absent\n  5 // default 🌖',
    'slots[cursor]=if value=choose(\n  found // argument\n ): value else: 5',
    'slots[cursor]=(if value=choose(found): value else: 5\n ) // closing delimiter',
    'slots[\n  cursor]=if value=choose(found): value else: 5',
  ]) {
    for (const eol of ['\n', '\r\n']) {
      const part = choice.replaceAll('\n', eol)
      const source = fixture.replace(/slots\[cursor\]=[^\n]+/, choice)
        .replace(' (slots[0],slots[1])', ' return (slots[0],slots[1])').replaceAll('\n', eol)
      const { sites, ...view } = read(source, 2)
      assert.ok(view.mixed && !view.paused, view.text)
      assert.deepEqual(preview(source, 2), view)
      assert.doesNotMatch(view.text, /throw new (?:globalThis\.)?RangeError/)
      const rows = view.text.split('\n')
      const first = source.indexOf(part)
      const authored = source.slice(0, first).split('\n').length
      for (const [index, line] of choice.split('\n').entries()) {
        const rendered = rows.findIndex((text, at) => view.lines[at] === authored + index &&
          text === '// qq | ' + (index === 0 ? ' ' : '') + line)
        assert.ok(rendered >= 0, line + '\n' + view.text)
      }
      for (const token of ['slots', 'cursor', 'choose', 'value=', '5']) {
        const start = source.indexOf(token, first)
        assert.ok(start >= first && start < first + part.length, token)
        const site = sites.find(site => site.start === start)
        assert.ok(site, token)
        const rendered = view.text.slice(0, site.at).split('\n').length
        assert.equal(view.lines[rendered - 1], source.slice(0, start).split('\n').length, token)
      }
    }
  }
}

function jsIndexedChoiceLiterals(read, preview) {
  const fixture = `choose(n uint) ?str: none
project() str uses alloc:
 slots str[1]
 slots[0]=if value=choose(1):
  value
 else:
  f"🪴 {choose(2)??"none"}"
 slots[0]
`
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const view = read(source, 2)
    const { sites, ...rows } = view
    assert.ok(view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, 2), rows)
    const start = source.indexOf('choose(2)')
    const site = sites.find(site => site.start === start)
    assert.equal(site?.value, 'choose', view.text)
    assert.equal(view.lines[view.text.slice(0, site.at).split('\n').length - 1],
      source.slice(0, start).split('\n').length)
    const raw = source.replace('f"🪴 {choose(2)??"none"}"', 'r"first 🪴' + eol + 'second"')
    const token = read(raw, 2).sites.find(site => site.start === raw.indexOf('r"first'))
    assert.equal(token?.sourceValue, 'r"first 🪴' + eol + 'second"')
    assert.equal(token.value, 'r"first 🪴\n// qq | second"')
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
