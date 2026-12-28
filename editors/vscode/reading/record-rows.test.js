const assert = require('node:assert/strict')

function omittedScalars(read, preview, style) {
  const slots = Array.from({ length: 21 }, (_, i) => `slot${i}`)
  const reordered = ['slot20=id', 'id', ...slots.slice(2, -1).reverse().map(key => `${key}=id`)]
  const original = `struct Reader: src const []byte,pos uint
reader(s const []byte) Reader: Reader{src=s}
reader_at(s const []byte,p uint) Reader: Reader{src=s,pos=p}
struct Options: id uint, active bool, scale f64, label str, __proto__,__size uint, class bool, class_ uint
defaults(id uint) Options:
 Options{
  id=id, // 🌿 keep with the authored argument
 }
inline(id uint) uint req Options{id=id}.id==id:
 id
formatted(id uint) Buf uses alloc: f"{Options{id=id}.label}"
struct Slots: a,b,c,d uint
mixed(a,b uint) Slots: Slots{d=a,b}
positional(a uint) Slots: Slots{a}
struct Wide: ${slots.join(',')} uint
wide(id uint) Wide: Wide{${reordered.join(',')}}
struct Inner: value uint
struct Outer: id uint, item Inner
unknown(id uint) Outer: Outer{id=id}
`
  for (const source of [original, original.replaceAll('\n', '\r\n')]) {
    const { sites, ...result } = read(source, style)
    const { text, lines } = result
    assert.ok(!result.paused, text)
    assert.deepEqual(preview(source, style), result)
    assert.ok(!result.mixed, text)
    if (style === 1) {
      assert.match(text, /return Reader\(src=s, pos=0\)/)
      assert.match(text, /return Reader\(src=s, pos=p\)/)
      assert.match(text, /id=id,\s+# 🌿 keep with the authored argument\s+active=False,\s+scale=0\.0,\s+label="",\s+__proto__=0,\s+_Options__size=0,\s+class__=False,\s+class_=0,/)
      assert.match(text, /# requires [^\n]*Options\(id=id, active=False,[^\n]*\)\.id == id/)
      assert.match(text, /return f"\{Options\(id=id, active=False, scale=0\.0, label='',/)
      assert.match(text, /return Slots\(d=a, b=b, a=0, c=0\)/)
      assert.match(text, /return Slots\(a, 0, 0, 0\)/)
      assert.match(text, /return Wide\(\s+slot20=id,\s+slot1=id,\s+slot19=id,[\s\S]*?slot2=id,\s+slot0=0,\s+\)/)
      assert.match(text, /return Outer\(id=id\)/)
    } else if (style === 2) {
      assert.match(text, /return \(\{ src: s, pos: 0 \} as Reader\)/)
      assert.match(text, /return \(\{ src: s, pos: p \} as Reader\)/)
      assert.match(text, new RegExp(
        /id: id,\s+\/\/ 🌿 keep with the authored argument\s+active: false,\s+scale: 0\.0,\s+/.source +
        /label: "",\s+\["__proto__"\]: 0,\s+__size: 0,\s+class: false,\s+class_: 0,/.source
      ))
      assert.match(text, /\/\/ requires [^\n]*\{ id: id, active: false,[^\n]*\} as Options\)\.id === id/)
      assert.match(text, /return \(\{ d: a, b, a: 0, c: 0 \} as Slots\)/)
      assert.match(text, /return new Slots\(a, 0, 0, 0\)/)
      assert.match(text, /return \(\{\s+slot20: id,\s+slot1: id,\s+slot19: id,[\s\S]*?slot2: id,\s+slot0: 0,\s+\} as Wide\)/)
      assert.match(text, /return \(\{ id: id \} as Outer\)/)
    } else {
      assert.match(text, /return Reader\{src: s\}/)
      assert.match(text, /return Reader\{src: s, pos: p\}/)
      assert.doesNotMatch(text, /active: false/)
    }
    const ctor = source.indexOf('src=s')
    assert.equal(sites.filter(site => site.start === ctor).length, 1)
    if (style !== 3) {
      const generated = style === 1 ? 'pos=0' : 'pos: 0'
      const start = text.indexOf(generated)
      assert.ok(start >= 0, text)
      assert.ok(sites.every(site => site.at < start || site.at >= start + generated.length))
    }
    for (const site of sites) {
      const row = text.slice(0, site.at).split('\n').length - 1
      assert.equal(lines[row], source.slice(0, site.start).split('\n').length, site.value)
    }
  }
}

function goPartialPositional(read, preview) {
  const fixture = `// Keep the values on their source rows. 🌿
struct Pack<T>: go T, qgo T, count uint, flag bool
struct Cell: first, second uint, active bool
generic(a,b uint) Pack<uint>:
 Pack<uint>{
  a, // first authored value
  b, // second authored value
 }
local(first uint) Cell: Cell{first}
mixed(a,b uint) Pack<uint>: Pack<uint>{flag=true, b, go=a}
keyed(a uint) Pack<uint>: Pack<uint>{flag=true, go=a}
complete(a,b uint) Cell: Cell{a,b,true}
empty() Cell: Cell{}
struct Blank: _ uint, flag bool
blank(a uint) Blank: Blank{a}
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const { sites, ...view } = read(source, 3)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, 3), view)
    assert.match(text, /return Pack\[uint\]\{\s+qqgo: a, \/\/ first authored value\s+qgo: b, \/\/ second authored value\s+\}/)
    assert.match(text, /return Cell\{first: first\}/)
    assert.match(text, /return Pack\[uint\]\{\s+flag: true,\s+qgo:\s+b,\s+qqgo:\s+a,\s+\}/)
    assert.match(text, /return Pack\[uint\]\{flag: true, qqgo: a\}/)
    assert.match(text, /return Cell\{\s+a,\s+b,\s+true,\s+\}/)
    assert.match(text, /return Cell\{\}/)
    assert.match(text, /return Blank\{a\}/)
    const row = (str, at) => str.slice(0, at).split('\n').length
    for (const [needle, key, value] of [
      ['a, // first authored', 'qqgo: ', 'a'],
      ['b, // second authored', 'qgo: ', 'b'],
      ['first}', 'first: ', 'first']
    ]) {
      const start = source.indexOf(needle)
      assert.ok(start >= 0, needle)
      const found = sites.filter(site => site.start === start)
      assert.equal(found.length, 1, needle)
      const [link] = found
      assert.equal(link.value, value)
      assert.equal(text.slice(link.at - key.length, link.at), key)
      assert.ok(sites.every(site => site.at < link.at - key.length || site.at >= link.at), key)
      assert.equal(lines[row(text, link.at) - 1], row(source, start), needle)
    }
    for (const comment of ['first authored value', 'second authored value']) {
      assert.equal(lines[row(text, text.indexOf(comment)) - 1], row(source, source.indexOf(comment)), comment)
    }
  }
}

module.exports = function (read, preview, style) {
  omittedScalars(read, preview, style)
  if (style === 3) goPartialPositional(read, preview)
  const source = `struct Pair: low,high uint
struct One: n uint
pair(x uint) Pair:
 Pair{x, // first

  // upper 🔹
  x+1}
single(x uint) One:
 One{
  x}
named(x uint) Pair:
 Pair{low=x,
  high=5}
mixed(x uint) Pair:
 Pair{x,
  high=6}
inline() Pair: Pair{low=1 high=2}
local(x uint) Pair:
 point=Pair{low=3,
  high=x+2}
 point
choice(v ?uint) uint:
 (if x=v: Pair{
  x,
  4
 } else: Pair{6,7}).high
foo() uint: 7
demo() uint:
 foo()
 Pair{low=1,
  high=2}.low
 return 9
`
  const { sites, ...view } = read(source, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.deepEqual(preview(source, style), view)
  const sourceRow = at => source.slice(0, at).split('\n').length
  const row = at => lines[text.slice(0, at).split('\n').length - 1]
  for (const word of ['x+1', '1}', 'x}', 'v: Pair']) {
    const site = sites.find(s => s.start === source.indexOf(word))
    assert.ok(site, word)
    assert.equal(row(site.at), sourceRow(site.start), word)
    assert.equal(text.slice(site.at, site.at + site.value.length), site.value)
  }
  for (const note of ['first', 'upper 🔹']) {
    assert.ok(text.includes(note), text)
    assert.equal(row(text.indexOf(note)), sourceRow(source.indexOf(note)))
  }
  assert.equal(text.split('\n')[lines.indexOf(5)], '')
  const fields = [
    'Pair{low', 'Pair{x,\n', 'high=5', 'high=6', 'Pair{low=3', 'high=x+2', 'Pair{low=1,', 'high=2}.low'
  ]
  for (const word of fields) {
    const site = sites.find(s => s.start === source.indexOf(word))
    assert.ok(site, word)
    assert.equal(row(site.at), sourceRow(site.start), word)
  }
  if (style === 2) {
    assert.match(text, /return \/\*\* @type \{Pair\} \*\/ \(\{\s+low: x,\s+high: 5,/)
    assert.match(text, /const point: Pair = \{\s+low: 3,\s+high: x \+ 2,/)
    assert.ok(text.includes('{ low: 1, high: 2 } as Pair'))
    assert.match(text, /foo\(\)\n  ;\/\*\* @type \{Pair\} \*\/ \(\{\s+low: 1,\s+high: 2,\s+\}\)\.low/)
  }
  const nested = `struct Pair: low,high uint
struct Data: cell Pair
struct Option: __proto__,count uint
read(x uint) uint:
 d=Data{cell=Pair{high=2, // inner }
  low=( // value
   x+1)
 }}
 o=Option{count=2,
  __proto__=5
 }.__proto__
 d.cell.low+o
next(x uint) uint:
 pair= // bounds
  // original order
  Pair {
   low:x,high:x+1
  }
 n=
  Pair { low:pair.high,high:pair.low }.low
 n
`
  const { sites: links, ...result } = read(nested, style)
  assert.ok(!result.paused && !result.mixed, result.text)
  assert.deepEqual(preview(nested, style), result)
  for (const name of ['Data{', 'Pair{', 'x+1', '__proto__=', '__proto__\n', 'Pair {\n', 'Pair { low:']) {
    assert.ok(links.some(s => s.start === nested.indexOf(name)), name)
  }
  for (const site of links) {
    const line = result.text.slice(0, site.at).split('\n').length - 1
    assert.equal(result.lines[line], nested.slice(0, site.start).split('\n').length, site.value)
  }
  assert.match(result.text, [
    /pair = \(  # bounds\n +# original order\n +Pair\(/,
    /const pair = \/\/ bounds\n +\/\/ original order\n +\/\*\* @type \{Pair\} \*\/ \(\{/,
    /pair := \/\/ bounds\n\t+\/\/ original order\n\t+Pair\{/
  ][style - 1])
  if (style === 2) {
    assert.ok(result.text.includes('["__proto__"]: 5'), result.text)
    assert.match(result.text, /const n =\n +\(\{ low: pair\.high, high: pair\.low \} as Pair\)\.low/)
  }
  if (style !== 3) assert.match(text, /Pair\(x, 4\)/)
  else goGenericFixedArray(read, preview)
}

function goGenericFixedArray(read, preview) {
  const fixture = `struct Shelf<T>: items T[2], count uint
plain() Shelf<byte>: Shelf<byte>{items=[1,2]}
partial(first byte) Shelf<byte>: Shelf<byte>{[first,2]}
multiline(first byte) Shelf<byte>:
 Shelf<byte>{
  items=[
   first, // The value remains on this row. 🌿
   2,
  ],
 }
preserve<T>(first,second T) Shelf<T>: Shelf<T>{items=[first,second]}
layer<T>(a,b,c,d T) Shelf<T[2]>: Shelf<T[2]>{items=[[a,b],[c,d]]}
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const { sites, ...view } = read(source, 3)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, 3), view)
    assert.match(view.text, /return Shelf\[byte\]\{items: \[2\]byte\{1, 2\}\}/)
    assert.match(view.text, /items: \[2\]byte\{\s+first, \/\/ The value remains on this row/)
    assert.match(view.text, /return Shelf\[byte\]\{items: \[2\]byte\{first, 2\}\}/)
    assert.match(view.text, /return Shelf\[T\]\{items: \[2\]T\{first, second\}\}/)
    assert.match(view.text, /return Shelf\[\[2\]T\]\{items: \[2\]\[2\]T\{\[2\]T\{a, b\}, \[2\]T\{c, d\}\}\}/)
    const row = (text, at) => text.slice(0, at).split('\n').length
    const start = source.indexOf('first, // The value')
    const links = sites.filter(site => site.start === start)
    assert.equal(links.length, 1)
    assert.equal(links[0].value, 'first')
    assert.equal(view.lines[row(view.text, links[0].at) - 1], row(source, start))
    for (const type of view.text.matchAll(/(?:\[2\])+(?:byte|T)(?=\{)/g)) {
      assert.ok(sites.every(site => site.at < type.index || site.at >= type.index + type[0].length), type[0])
    }
  }
}
