const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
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
}
