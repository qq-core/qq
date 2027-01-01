const assert = require('node:assert/strict')

function shadowed(read, style) {
  const source = `struct Block: x uint
pair() (uint,uint): (2,3)
copy(x ?uint) uint:
 if x=x:
  b=Block{=x}
  y=0
  x,y=pair()
  return x+y+b.x
 while x=x: return x
 0
`
  const { text, mixed, paused, sites } = read(source, style)
  assert.ok(!mixed && !paused, text)
  const local = sites.find(s => s.start === source.indexOf('x=x')).value
  if (style === 1) {
    assert.match(local, /^qq_option\d+_*$/)
    assert.ok(text.includes(`Block(x=${local})`) && text.includes(`${local}, y = pair()`), text)
    assert.match(text, /while \((qq_option\d+_*) := x\) is not None:\s+return \1/)
  } else {
    assert.equal(local, 'x')
    assert.equal((text.match(/let x = qq_option\d+/g) || []).length, 2, text)
    assert.match(text, /\{ x \} as Block/)
  }
}

function destination(read, style) {
  const source = `fresh(input ?uint) uint:
 x=if x=input: x+1 else: 9
 x
`
  const { text, mixed, paused } = read(source, style)
  assert.ok(!mixed && !paused, text)
  if (style === 1) {
    assert.match(text, /if \((qq_option\d+) := input\) is not None:\s+(qq_dest\d+) = \1 \+ 1\s+else:\s+\2 = 9\s+x = \2/)
  } else {
    assert.match(text, /let (qq_dest\d+)[\s\S]*?let x = qq_option\d+\s+\1 = x \+ 1[\s\S]*?x = \1/)
  }
}

module.exports = function checkBindings(read, style) {
  shadowed(read, style)
  destination(read, style)
  assigned(read, style)
  unresolved(read, style)
  hiddenType(read, style)
  if (style === 2) jsKeys(read)
  payload(read, style)
  alternate(read, style)
  scalarWrites(read, style)
  if (style === 1) implicit(read)
  if (style === 1) deferred(read)
}

function implicit(read) {
  const src = 'read(src ?uint) uint:\n if column=src: return column\n column.offset()\n'
  const { text, mixed, paused } = read(src, 1)
  assert.ok(!mixed && !paused, text)
  assert.match(text, /if \((qq_option\d+_*) := src\) is not None:\s+return \1\s+return column.offset\(\)/)
}

function deferred(read) {
  const src = 'bump(src ?uint) uint:\n if x=src:\n  defer {x++}\n  return x\n 0\n'
  const { text, mixed, paused } = read(src, 1)
  assert.ok(!mixed && !paused, text)
  assert.match(text, /if \((qq_option\d+_*) := src\)[\s\S]*?nonlocal \1\s+\1 \+= 1/)
}

function payload(read, style) {
  const src = `pick(flag bool, opt ?bool, n uint, entry ?(uint,uint)) uint:
 active=flag
 if ready=active: return 7
 if maybe=opt: return 5
 if value=n: return value
 if row=entry: return row.1
 0
`
  const { text, mixed, paused } = read(src, style)
  assert.ok(!mixed && !paused, text)
  if (style === 1) {
    assert.match(text, /if \(qq_option\d+ := active\):/)
    assert.match(text, /if \(qq_option\d+ := opt\) is not None:/)
    assert.match(text, /if \(qq_option\d+ := n\) != 0:/)
    assert.match(text, /return qq_option\d+\[1\]/)
  } else {
    assert.match(text, /const (qq_option\d+) = active\s+if \(\1\) \{/)
    assert.match(text, /const (qq_option\d+) = opt\s+if \(\1 !== null\) \{/)
    assert.match(text, /const (qq_option\d+) = n\s+if \(\1 !== 0\) \{/)
    assert.match(text, /return row\[1\]/)
  }
}

function alternate(read, style) {
  const source = 'choose_second(data,other ?uint) uint:\n if word1=data: return word1\n elif class=other: return class+1\n 9\n'
  const { text, mixed, paused, sites } = read(source, style)
  assert.ok(!mixed && !paused, text)
  const both = sites.filter(s => (s.sourceValue ?? s.value) === 'class')
  assert.deepEqual(both.map(s => s.start), [source.indexOf('class='), source.indexOf('class+')])
  assert.equal(both[0].value, both[1].value)
  if (style === 1) assert.match(both[0].value, /^qq_option\d+_*$/)
  else assert.match(text, /let \$class = qq_option\d+\s+return \$class \+ 1/)
}

function scalarWrites(read, style) {
  const source = `pick(src ?bool) uint:
 if x=src:
  active=x
  active=false
  if ready=active: return 1
 for i..2:
  if n=i: return n+1
 0
`
  const { text, mixed, paused } = read(source, style)
  assert.ok(!mixed && !paused, text)
  if (style === 1) {
    assert.match(text, /if \(qq_option\d+ := active\):/)
    assert.match(text, /if \(qq_option\d+ := i\) != 0:/)
  } else {
    assert.match(text, /const (qq_option\d+) = active\s+if \(\1\) \{/)
    assert.match(text, /const (qq_option\d+) = i\s+if \(\1 !== 0\) \{/)
  }
}

function assigned(read, style) {
  const fixture = `step(flag bool,input ?uint) uint:
 x=3
 x=if flag:
  if x=input: return x
  x+2
 else: 9
 x
split(input ?uint) uint:
 x=3
 x=( // destination
  if x=input: x+1 else: 9)
 x
hidden(input ?uint) uint:
 x=3
 x=if value=input:
  x uint=7
  x+value
 else: 9
 x
fresh(input ?uint) uint:
 x=if x=input:
  x+1
 else: 9
 x
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const { text, sites, lines, mixed, paused } = read(source, style)
    assert.ok(!mixed && !paused, text)
    const step = text.slice(0, text.indexOf('split('))
    assert.doesNotMatch(step, /x = qq_dest/)
    assert.match(text, /(qq_dest\d+) = x \+ (?:value|qq_option\d+)[\s\S]*?x = \1/)
    const row = (input, offset) => input.slice(0, offset).split('\n').length
    for (const anchor of ['x=if value', 'x=if x', 'x=(']) {
      const start = source.indexOf(anchor)
      const links = sites.filter(s => s.start === start)
      assert.equal(links.length, 1, anchor)
      assert.equal(lines[row(text, links[0].at) - 1], row(source, start), anchor)
    }
  }
}

function unresolved(read, style) {
  const source = `test_value<T>(x T) uint:
 if value=x: return 1
 0
repeat<T>(x T) uint:
 while item=x: return 1
 0
known<T>(x ?T) uint:
 if value=x: return 2
 0
`
  const { text, mixed, paused } = read(source, style)
  assert.ok(mixed && !paused, text)
  assert.match(text, /qq \|  if value=x: return 1/)
  assert.match(text, /qq \|  while item=x: return 1/)
  assert.match(text, style === 1 ? /is not None:\s+return 2/ : /!== null\) \{\s+let value = \w+\s+return 2/)
}

function hiddenType(read, style) {
  const source = `enum Shade: light,dark
pick(x uint) Shade:
 while Shade=x:
  Shade=1
  return .dark
 .light
shade(input ?uint) Shade:
 Shade=if value=input: Shade.light else: Shade.dark
 Shade
`
  const { text, mixed, paused, sites } = read(source, style)
  assert.ok(mixed && !paused, text)
  assert.match(text, /qq \|  Shade=if value=input:/)
  assert.match(text, /return Shade\.dark/)
  const names = sites.filter(site => site.start === source.indexOf('Shade=x') || site.start === source.indexOf('Shade=1'))
  assert.equal(names.length, 2)
  assert.match(names[0].value, /^qq_(guard|option)\d+/)
  assert.equal(names[0].value, names[1].value)
}

function jsKeys(read) {
  const source = `enum Shade: light,dark
struct Data: Shade uint
pick(x uint) Data:
 if Shade=x: return Data{=Shade}
 Data{Shade=0}
half(x uint) uint:
 if Math=x: return Math/2
 0
`
  const { text, mixed, paused } = read(source, 2)
  assert.ok(!mixed && !paused, text)
  assert.match(text, /let (qq_guard\d+) = \w+\s+return \{ Shade: \1 \} as Data/)
  assert.match(text, /let (qq_guard\d+) = \w+\s+return Math\.trunc\(\1 \/ 2\)/)
}
