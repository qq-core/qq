const assert = require('node:assert/strict')

const fixture = `pick(calls *uint,input ?uint,skip bool) ?uint:
 *calls+=1
 if skip: return none
 input
choose(calls *uint,input ?uint,skip bool) uint:
 if input=pick(calls,
  input,skip): // present
  input++
  return input
 // The next arm sees the outer input.
 elif other=pick(calls,input,false):
  return other+10
 93
truth(input ?bool) uint:
 if active=input:
  if active: return 2
  return 1
 0
indexed(items []uint,index uint) uint:
 if items?[index] as value:
  return value
 19
discard(input ?uint) uint:
 if _=input: return 7
 20
postfix(calls *uint,input ?uint,skip bool) uint:
 if pick(calls,input,
  skip) as item: // postfix binding
  return item
 31
`

const scopeFixture = `struct Holder:
 value uint
 next ?uint

local(input ?uint) uint:
 x uint=3
 x=if x=input: x+1 else: 9
 x

deref(ptr *uint,input ?uint) uint:
 *ptr=if ptr=input: ptr+1 else: 9
 *ptr

field(h *Holder,input ?uint) uint:
 h.value=if h=input: h+2 else: 20
 h.value

Holder.implicit(input ?uint) uint:
 value=if value=input: value+3 else: 30
 value

fields(use h *Holder,input ?uint) uint:
 value=if value=input: value+4 else: 40
 value

Holder.option() ?uint: next

record(input ?Holder) uint:
 if input=input: return input.value
 elif other=input: return other.value+1
 51

member(h *Holder) uint:
 if next=h.next: return next
 61

method(h *Holder) uint:
 if next=h.option(): return next
 71

identity<T>(input ?T) ?T: input

generic(input ?uint) uint:
 if input=identity<uint>(input): return input
 elif other=identity<uint>(input): return other+1
 81

initialized(input ?uint) uint:
 typed ?uint=input
 inferred=identity<uint>(typed)
 if inferred=inferred: return inferred
 elif other=inferred: return other+1
 91

tupled(input ?(uint,uint)) uint:
 if pair=input: return pair.0+pair.1
 101

nested(input ? ?uint) uint:
 if outer=input:
  if inner=outer: return inner
  return 111
 121

keyword(input ?uint) uint:
 if map=input: return map+1
 130

empty(input ?uint) uint:
 if ignored=input {} // keep this on the guard
 131
`

const rowAt = (text, start) => text.slice(0, start).split('\n').length

module.exports = function checkOptionalStatementGuards(read, style) {
  if (style !== 3) return require('./guard-bindings.test')(read, style)
  checkScope(read)
  checkNestedPlaces(read)
  checkOriginalTypes(read)
  checkExitDestinations(read)
  checkReassignments(read)
  checkHelperShadows(read)
  checkFreshPlaces(read)
  checkScalarGuards(read)
  checkDeclaredGuards(read)
  checkLoopBindings(read)
  checkInterpolatedName(read)
  const freshSource = 'fresh(input ?uint) uint:\n x=if x=input: x+1 else: 9\n x\n'
  for (const source of [freshSource, freshSource.replaceAll('\n', '\r\n')]) {
    const fresh = read(source, 3)
    assert.ok(!fresh.mixed && !fresh.paused, fresh.text)
    assert.match(fresh.text, /(qq_dest\d+) := &x[\s\S]*?\*\1 = x \+ 1/)
    assert.equal(fresh.sites.filter(site => site.start === source.indexOf('x=if')).length, 1)
  }
  checkRawShadows(read)
  const callable = 'x(input ?uint) ?uint: input\nchoose(input ?uint) uint:\n x=if x=x(input): x+1 else: 9\n x\n'
  for (const source of [callable, callable.replaceAll('\n', '\r\n')]) {
    const result = read(source, 3)
    assert.ok(result.mixed && !result.paused, result.text)
    assert.match(result.text, /x=if x=x\(input\): x\+1 else: 9/)
  }
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const {text, lines, sites, mixed, paused} = read(source, style)
    assert.ok(!mixed && !paused, text)
    const names = ['input=pick', 'other=pick', 'active=input', 'value:', '_=input', 'item:']
    for (const name of names) {
      const offset = source.indexOf(name)
      const hits = sites.filter(site => site.start === offset)
      assert.equal(hits.length, 1, name)
      const [site] = hits
      assert.equal(site.sourceValue, name.split(/[=:]/)[0])
      assert.equal(lines[rowAt(text, site.at) - 1], rowAt(source, offset), name)
      assert.match(site.value, /^qq_option\d+_*$/)
    }
    assert.match(text, /if (qq_option\d+) := pick\(\s*calls,\s*input,\s*skip,?\s*\); \1 != nil \{ \/\/ present/)
    assert.match(text, /input := \*qq_option\d+\s+_ = input\s+input\+\+\s+return input/)
    assert.match(text, /else if (qq_option\d+) := pick\(calls, input, false\); \1 != nil \{\s+other := \*\1/)
    assert.match(text, /if (qq_option\d+) := input; \1 != nil \{\s+active := \*\1[\s\S]*?if active \{/)
    assert.match(text, /if (qq_option\d+) := get_optional\(items, index\); \1 != nil \{\s+value := \*\1/)
    assert.match(text, /if (qq_option\d+) := input; \1 != nil \{\s+return 7/)
    assert.match(text, /\); (qq_option\d+) != nil \{ \/\/ postfix binding\s+item := \*\1/)
  }

  for (const head of ['shadow(nil uint,input ?uint)', 'shadow<nil>(input ?uint)']) {
    const result = read(`${head} uint:\n if value=input: return value\n 22\n`, style)
    assert.ok(result.mixed && !result.paused, result.text)
  }
}

function checkScope(read) {
  for (const source of [scopeFixture, scopeFixture.replaceAll('\n', '\r\n')]) {
    const {text, lines, sites, mixed, paused} = read(source, 3)
    assert.ok(!mixed && !paused, text)
    const anchors = ['x=if', 'x=input', '*ptr=if', 'ptr=input', 'h.value=if', 'h=input', 'value=if',
      'input=input', 'other=input', 'next=h.next', 'next=h.option', 'input=identity',
      'inferred=inferred', 'pair=input', 'outer=input', 'inner=outer', 'map=input', 'ignored=input']
    for (const anchor of anchors) {
      const offset = source.indexOf(anchor) + Number(anchor.startsWith('*'))
      const hits = sites.filter(site => site.start === offset)
      assert.equal(hits.length, 1, anchor)
      assert.equal(lines[rowAt(text, hits[0].at) - 1], rowAt(source, offset), anchor)
    }
    for (const destination of [/&x/, /ptr/, /&h\.value/, /&self\.value/]) {
      assert.match(text, new RegExp('(qq_dest\\d+) := ' + destination.source + '\\n[\\s\\S]*?\\*\\1 = '))
    }
    assert.match(text, /if (qq_option\d+) := input; \1 != nil \{\s+input := \*\1/)
    assert.match(text, /else if (qq_option\d+) := input; \1 != nil \{\s+other := \*\1/)
    assert.match(text, /if (qq_option\d+) := h\.option\(\); \1 != nil \{\s+next := \*\1/)
    assert.match(text, /if (qq_option\d+) := identity\[uint\]\(input\); \1 != nil \{\s+input := \*\1/)
    assert.match(text, /if (qq_option\d+) := outer; \1 != nil \{\s+inner := \*\1/)
    assert.match(text, /if (qq_option\d+) := input; \1 != nil \{ \/\/ keep this on the guard\s+\}/)
    assert.match(text, /qmap := \*qq_option\d+[\s\S]*?return qmap \+ 1/)
    assert.doesNotMatch(text, /ignored :=/)
  }
}

function checkRawShadows(read) {
  const cases = [
    ['struct Counter: value uint\nCounter.f(option ?uint) uint:', 'if self=option: return value+self', '15'],
    ['struct Counter: value uint\nf(use h *Counter,option ?uint) uint:', 'if h=option: return value+h', '25'],
    ['f(option ?uint) uint:', 'if uint=option: return uint as uint', '35'],
    ['struct Counter: value uint\nf(input ?Counter) uint:', 'if nil=input: return nil.value', '45'],
    ['struct Counter: value uint\nf(nil uint,input ?Counter) uint:', 'if value=input: return value.value', 'nil'],
    ['struct Owner: value uint\nOwner.close(): {}\nf(input ?Owner) uint:', 'if value=input: return value.value', '55'],
  ]
  for (const [head, guard, otherwise] of cases) {
    for (const eol of ['\n', '\r\n']) {
      const source = [head, ' ' + guard, ' ' + otherwise, ''].join('\n').replaceAll('\n', eol)
      const result = read(source, 3)
      assert.ok(result.mixed && !result.paused, result.text)
      assert.ok(result.text.includes(guard), result.text)
      assert.doesNotMatch(result.text, /!= nil/)
    }
  }
}


function checkGuardLink(source, view, anchor, rendered) {
  const offset = source.indexOf(anchor)
  assert.ok(offset >= 0, anchor)
  const hits = view.sites.filter(site => site.start === offset)
  assert.equal(hits.length, 1, `${anchor}\n${view.text}`)
  const [site] = hits
  const name = anchor.match(/^\w+/)[0]
  assert.equal(site.sourceValue ?? site.value, name)
  assert.equal(view.lines[rowAt(view.text, site.at) - 1], rowAt(source, offset), anchor)
  assert.match(site.value, rendered ?? new RegExp(`^${name}$`))
}

function bothEndings(read, fixture, check) {
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const result = read(source, 3)
    assert.ok(!result.paused, result.text)
    check(source, result)
  }
}

function checkDeclaredGuards(read) {
  const code = `struct State: saved ?uint
mut store State
load() uint uses state:
 let saved=store.saved else: return 11
 saved
step(n ?*uint) uint:
 let line=n else: return 13
 *line
read(calls *uint,n ?uint,skip bool) ?uint!bad:
 *calls+=1
 if skip: fail bad
 n
fetch(calls *uint,n ?uint,skip bool) uint!bad:
 let count=read(calls,n,skip)? else: return 17
 count
`
  bothEndings(read, code, (source, view) => {
    const {text} = view
    assert.ok(!view.mixed, text)
    for (const anchor of ['saved=store', 'line=n', 'count=read']) checkGuardLink(source, view, anchor, /^qq_value\d+$/)
    assert.match(text, /(qq_value\d+) := store\.saved\s+if \1 == nil \{\s+return 11\s+\}\s+saved := \*\1/)
    assert.match(text, /(qq_value\d+) := n\s+if \1 == nil \{\s+return 13\s+\}\s+line := \*\1/)
    assert.equal(text.split('read(calls, n, skip)').length, 2, text)
    assert.match(text, /(qq_value\d+), (\w+) := read\(calls, n, skip\)\s+if \2 != nil \{\s+return 0, \2\s+\}\s+if \1 == nil \{\s+return 17, nil\s+\}\s+count := \*\1/)
  })
  const records = `struct Span: len uint
struct Wrap: part Span
size(input ?Wrap) uint:
 let row=input else: return 19
 row.part.len
`
  bothEndings(read, records, (source, view) => {
    assert.ok(!view.mixed, view.text)
    checkGuardLink(source, view, 'row=input', /^qq_value\d+$/)
    assert.match(view.text, /row := \*qq_value\d+[\s\S]*return row\.part\.len/)
  })
  bothEndings(read, records + 'Span.close() {}\n', (source, view) => {
    assert.ok(view.mixed && view.text.includes('let row=input else:'), view.text)
    checkGuardLink(source, view, 'row=input')
  })
  // The projected error needs a result type and an unambiguous zero value.
  bothEndings(read, `checked(ok bool) ?uint!bad:
 if !ok: fail bad
 none
infer(ok bool,n uint)!bad:
 let x=checked(ok)? else: return n
 x
shadow(ok bool,new uint) [2]uint!bad:
 let x=checked(ok)? else: return [0,new]
 [x,new]
`, (source, view) => {
    assert.match(view.text, /qq [|] infer\(ok bool/)
    assert.match(view.text, /return func\(\) \(z \[2\]uint\) \{ return \}\(\), err/)
    assert.doesNotMatch(view.text, /\*new\(/)
  })
}

function checkLoopBindings(read) {
  bothEndings(read, `enabled(x bool) bool: x
probe(x bool,n uint) uint:
 while enabled(
  x) as ready: return 1
 while value=n: return value
 0
`, (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.match(view.text, /(qq_guard\d+) := enabled\([\s\S]*?if !\1 \{/)
    assert.match(view.text, /(qq_guard\d+) := n\s+if \1 == 0 \{/)
    checkGuardLink(source, view, 'ready:', /^qq_guard\d+$/)
    checkGuardLink(source, view, 'value=n', /^qq_guard\d+$/)
  })
}

function checkNestedPlaces(read) {
  const cases = [
    [`nested(flag bool,input ?uint) uint:
 x=3
 x=if flag:
  if x=input: x+1 else: 9
 else: 17
 x
`, 'if x=input: x+1 else: 9', 'x=input'],
    [`struct Holder: value uint
nested(h *Holder,flag bool,input ?uint) uint:
 h.value=match flag:
  true:
   if h=input: h+2 else: 20
  false: 30
 h.value
`, 'if h=input: h+2 else: 20', 'h=input'],
    [`nested(flag bool,input ?uint) uint:
 x=3
 x=if flag:
  trust { if x=input: x+3 else: 10 }
 else: 18
 x
`, 'trust { if x=input: x+3 else: 10 }', 'x=input'],
  ]
  for (const [fixture, guard, anchor] of cases) {
    bothEndings(read, fixture, (source, view) => {
      assert.ok(view.mixed && view.text.includes(guard), view.text)
      checkGuardLink(source, view, anchor)
    })
  }
  bothEndings(read, `selected(input,other ?uint) uint:
 x=3
 x=if x=input:
  if inner=other: x+inner else: 7
 else: 8
 x
`, (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.match(view.text, /(qq_dest\d+) := &x[\s\S]*?\*\1 = x \+ inner[\s\S]*?\*\1 = 7[\s\S]*?\*\1 = 8/)
    checkGuardLink(source, view, 'x=if')
    checkGuardLink(source, view, 'x=input', /^qq_option\d+_*$/)
    checkGuardLink(source, view, 'inner=other', /^qq_option\d+_*$/)
  })
  bothEndings(read, `direct(input ?uint) uint:
 x=3
 x=if value=input:
  x uint=7
  x+value
 else: 9
 x
`, (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.match(view.text, /(qq_dest\d+) := &x[\s\S]*?var x uint = 7\s+\*\1 = x \+ value/)
    checkGuardLink(source, view, 'x=if')
    checkGuardLink(source, view, 'value=input', /^qq_option\d+_*$/)
  })
}

function checkOriginalTypes(read) {
  const records = `struct Owner: value uint
Owner.close() {}
struct Rich: value uint
struct Plain: value uint
Rich.make() ?Owner: Owner{value=value}
Plain.make() ?uint: value
`
  bothEndings(read, records + `from_origin(r Rich,p Plain,active bool) uint:
 acquired=r.make()
 if active:
  r Plain=p
  _=r
  if item=acquired: return item.value
  return 7
 9
`, (source, view) => {
    assert.ok(view.mixed && view.text.includes('if item=acquired: return item.value'), view.text)
    checkGuardLink(source, view, 'item=acquired')
  })
  bothEndings(read, records + `from_plain(p Plain,r Rich,active bool) uint:
 stored=p.make()
 if active:
  p Rich=r
  _=p
  if value=stored: return value
  return 7
 9
`, (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.match(view.text, /if (qq_option\d+) := stored; \1 != nil \{\s+value := \*\1/)
    checkGuardLink(source, view, 'value=stored', /^qq_option\d+_*$/)
  })
  bothEndings(read, `struct Owner: value uint
Owner.close() {}
pair<T>(value T) ?(T,uint): (value,5)
struct T: value uint
struct Box<T>: next ?T
from_generic(input Owner) uint:
 if parts=pair<Owner>(input): return parts.1
 12
from_field(box const *Box<Owner>) uint:
 if item=box.next: return item.value
 13
`, (source, view) => {
    assert.ok(view.mixed && view.text.includes('if parts=pair<Owner>(input): return parts.1'), view.text)
    assert.ok(view.text.includes('if item=box.next: return item.value'), view.text)
    checkGuardLink(source, view, 'parts=pair')
    checkGuardLink(source, view, 'item=box.next')
  })
}

function checkFreshPlaces(read) {
  const cases = [
    ['const retained=11', 'retained', 'chosen+retained'],
    ['extern fn external(input uint) uint', 'external', 'external(chosen)'],
    ['import names.*', 'imported', 'imported(chosen)'],
  ]
  for (const [head, destination, rhs] of cases) {
    const assignment = `${destination}=if chosen=input: ${rhs} else: 17`
    bothEndings(read, `${head}\nchoose(input ?uint) uint:\n ${assignment}\n ${destination}\n`, (source, view) => {
      assert.ok(view.mixed && view.text.includes(assignment), view.text)
      checkGuardLink(source, view, `${destination}=if`)
      checkGuardLink(source, view, 'chosen=input')
    })
  }
}

function checkScalarGuards(read) {
  bothEndings(read, `choose(flag bool,count int,ptr *uint) uint:
 if active=flag:
  if active: return 1
 elif number=count:
  if number<0: return 2
  return 3
 elif value=ptr:
  return *value
 0
`, (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.match(view.text, /if (qq_guard\d+) := flag; \1 \{\s+active := \1[\s\S]*?if active \{/)
    assert.match(view.text, /else if (qq_guard\d+) := count; \1 != 0 \{\s+number := \1/)
    assert.match(view.text, /else if (qq_guard\d+) := ptr; \1 != nil \{\s+value := \1/)
    for (const anchor of ['active=flag', 'number=count', 'value=ptr']) {
      checkGuardLink(source, view, anchor, /^qq_guard\d+_*$/)
    }
  })
}


function checkInterpolatedName(read) {
  const fixture = `import names.*
render(flag bool) Buf uses alloc:
 if active=flag: return f"{name}"
 Buf{}
`
  const ordinary = read(fixture, 3)
  const temporary = ordinary.text.match(/if (qq_guard\d+) := flag/)?.[1]
  assert.ok(temporary, ordinary.text)
  bothEndings(read, fixture.replace('{name}', `{${temporary}}`), (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.ok(view.text.includes(`if ${temporary}_ := flag`), view.text)
    checkGuardLink(source, view, `${temporary}}`)
  })
}

function checkExitDestinations(read) {
  const cases = [
    [`both(input ?uint) uint:
 x uint=3
 x=if got=input: return got+10 else: return 20
 x
`, 'x=if', '&x'],
    [`struct Holding: value uint
field(h *Holding,input ?uint) uint:
 h.value=if got=input: return got+30 else: return 40
 h.value
`, 'h.value=if', '&h.value'],
    [`defaulted(input ?uint) uint:
 x=if got=input: return got+50 else: 60
 x
`, 'x=if', '&x'],
  ]
  for (const [fixture, anchor, address] of cases) {
    bothEndings(read, fixture, (source, view) => {
      assert.ok(!view.mixed, view.text)
      const name = view.text.match(/(qq_dest\d+_*) := /)?.[1]
      assert.ok(name, view.text)
      const capture = view.text.indexOf(`${name} := ${address}`)
      const discard = view.text.indexOf(`_ = ${name}`)
      const guard = view.text.indexOf('if qq_option')
      assert.ok(capture >= 0 && capture < discard && discard < guard, view.text)
      checkGuardLink(source, view, anchor)
      checkGuardLink(source, view, 'got=input', /^qq_option\d+_*$/)
    })
  }
}

function checkReassignments(read) {
  const prelude = 'maybe(input ?uint) ?uint: input\n'
  bothEndings(read, prelude + `same(input,other ?uint) uint:
 value=maybe(input)
 value=other
 if selected=value: return selected+10
 70
written(input ?uint) uint:
 value ?uint=input
 value=none
 if item=value: return item+30
 90
`, (source, view) => {
    assert.ok(!view.mixed, view.text)
    assert.match(view.text, /value = other\s+if (qq_option\d+) := value; \1 != nil/)
    assert.match(view.text, /value = nil\s+if (qq_option\d+) := value; \1 != nil/)
    for (const anchor of ['selected=value', 'item=value']) checkGuardLink(source, view, anchor, /^qq_option\d+_*$/)
  })
  for (const update of [' value=0', ' if replace:\n  value=0']) {
    bothEndings(read, prelude + `lift(input ?uint,replace bool) uint:
 value=maybe(input)
${update}
 if selected=value: return selected+20
 80
`, (source, view) => {
      assert.ok(view.mixed && view.text.includes('if selected=value: return selected+20'), view.text)
      checkGuardLink(source, view, 'selected=value')
    })
  }
}

function checkHelperShadows(read) {
  const cases = [
    ['', 'choose', 'choose+(if choose==2: 9 else: 12)'],
    ['total(p (uint,uint)) uint: p.0+p.1\n', 'tuple', 'total((tuple,2))'],
    ['rescue() uint!missing: fail missing\n', 'onError', '1+(rescue() catch { _: onError })'],
    ['', 'unwrap_or_trap', 'unwrap_or_trap+(input ?? trap())'],
  ]
  for (const [prelude, name, value] of cases) {
    const guard = `if ${name}=input: return ${value}`
    bothEndings(read, prelude + `shadow(input ?uint) uint:\n ${guard}\n 0\n`, (source, view) => {
      assert.ok(view.mixed && view.text.includes(guard), view.text)
      checkGuardLink(source, view, `${name}=input`)
    })
  }
}
