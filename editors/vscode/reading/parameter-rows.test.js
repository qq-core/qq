const assert = require('node:assert/strict')

function genericReceiver(read, preview, style) {
  const fixture = `// Receiver and method type parameters 🧩
struct Pair<L,R>:
 left L
 right R
Pair<L,R>.first() L: left
Pair<L,R>.take<U>(fallback U) U: fallback
identity<T>(value T) T: value
struct Flag<class>: active class
Flag<class>.visible() bool: true
main() uses io:
 pair=Pair<int,bool>{left=17,right=true}
 print_i(pair.first())
 print_u(pair.take<uint>(23))
`
  const box = 'struct Box<T>: value T'
  const method = 'Box<T>.take<U>(use flag *Flag, fallback U) U: fallback'
  for (const eol of ['\n', '\r\n']) {
    const duplicate = [box, 'Box<T>.take<T>(value T) T: value', ''].join(eol)
    const paused = read(duplicate, style)
    assert.ok(paused.paused, paused.text)
    assert.deepEqual(paused.lines, [])
    assert.deepEqual(paused.sites, [])
    assert.deepEqual(preview(duplicate, style), paused)

    // A valid method with two sources of implicit fields stays in qq.
    const raw = [box, 'struct Flag: seen bool', method, ''].join(eol)
    const { sites: rawSites, ...rawView } = read(raw, style)
    assert.ok(rawView.mixed && !rawView.paused, rawView.text)
    assert.deepEqual(preview(raw, style), rawView)
    const row = rawView.text.split('\n').indexOf('// qq | ' + method)
    assert.equal(rawView.lines[row], 3)
    const take = rawSites.find(site => site.start === raw.indexOf('take'))
    assert.ok(take, rawView.text)
    assert.equal(take.value, 'take')
    assert.equal(take.at, rawView.text.indexOf('take'))

    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, style), view)
    const { text, lines } = view
    if (style === 3) {
      assert.match(text, /func qq_Pair_take\[U, L, R any\]\(self \*Pair\[L, R\]/)
      assert.match(text, /qq_Pair_take\[uint\]\(&pair, 23\)/)
      const start = source.indexOf('Pair<L,R>.take')
      const at = text.indexOf('Pair[L, R]', text.indexOf('func qq_Pair_take'))
      for (const [offset, column] of [[5, 5], [7, 8]]) {
        const hits = sites.filter(site => site.start === start + offset)
        assert.deepEqual(hits.map(site => site.at), [at + column])
        assert.equal(lines[text.slice(0, at).split('\n').length - 1], source.slice(0, start).split('\n').length)
      }
      continue
    }
    for (const [method, typeNames] of [['first', '<L, R>'], ['take', '<L, R, U>']]) {
      const receiver = text.indexOf('function ' + method + typeNames + '(this: Pair<L, R>')
      assert.ok(receiver >= 0, text)
      const typeStart = receiver + ('function ' + method + '<').length
      const at = text.indexOf('Pair<L, R>', receiver)
      const start = source.lastIndexOf('Pair<L,R>', source.indexOf('.' + method))
      for (const [offset, column] of [[5, 5], [7, 8]]) {
        const hits = sites.filter(site => site.start === start + offset)
        assert.deepEqual(hits.map(site => site.at), [at + column])
        assert.equal(lines[text.slice(0, at).split('\n').length - 1], source.slice(0, start).split('\n').length)
      }
      assert.equal(sites.some(site => site.at >= typeStart && site.at < typeStart + 4), false)
    }
    assert.match(text, /function identity<T>\(value: T\): T/)
    assert.ok(text.includes("function visible<$class>(this: Flag<$class>): boolean"), text)
  }
}

module.exports = function (read, preview, style) {
  if (style !== 1) genericReceiver(read, preview, style)
  const source = `score( // options )
 left,right uint, // pair

 // bonus 🏷
 bias uint=0x3,
 scale uint=(
  2+1
 ),
) uint:
 (left+right+bias)*scale
callback(seed uint,
 apply fn(uint) uint) uint: apply(seed)
tail(x uint, // note )
) uint: x
struct Unit: size uint
Unit.weight(
 scale uint=1, // multiplier
) uint: self.size*scale
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.mixed && !view.paused, view.text)
  assert.deepEqual(preview(source, style), view)
  const lines = view.text.split('\n')
  assert.equal(lines[view.lines.indexOf(3)], '')
  for (const comment of ['options )', 'pair', 'bonus 🏷', 'note )', 'multiplier']) {
    const row = lines.findIndex(s => s.includes(comment))
    assert.equal(view.lines[row], source.slice(0, source.indexOf(comment)).split('\n').length)
  }
  for (const word of ['left', 'right', '0x3', 'scale', '2', 'apply', 'weight']) {
    assert.ok(sites.some(s => s.start === source.indexOf(word)), word)
  }
  for (const site of sites) {
    const row = view.text.slice(0, site.at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, site.start).split('\n').length, site.value)
    assert.equal(view.text.slice(site.at, site.at + site.value.length), site.value)
  }
  checkGroupedParameters(read, preview, style)
  checkDefaultParameters(read, preview, style)
  if (style === 3) {
    assert.match(view.text, /scale uint, \/\/ multiplier\n\s*\/\/ default scale = 1/)
    assert.match(view.text, /bias uint, \/\/ default bias = 3/)
    assert.match(view.text, /\/\/ default scale =\n\s*\/\/ 2 \+ 1/)
  }
}

const defaults = `score(
 left,right uint=((2)),
 scale uint=((
  13+7
 )),
) uint:
 left+right+scale
`

function checkDefaultParameters(read, preview, style) {
  for (const eol of ['\n', '\r\n']) {
    const source = defaults.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    for (const value of ['2', '13', '7']) {
      const start = source.indexOf(value)
      const matches = sites.filter(site => site.start === start)
      assert.deepEqual(matches.map(site => site.value), [value], view.text)
      const row = view.text.slice(0, matches[0].at).split('\n').length - 1
      assert.equal(view.lines[row], source.slice(0, start).split('\n').length, value)
    }
  }
}

const grouped = `// The names share the annotation on the final parameter row 🧷
struct Weight: value uint
combine(
 lighter, // first input
 middle,
 heavier Weight, // shared type
 extra Weight,
) uint:
 lighter.value+middle.value+heavier.value+extra.value
pair(left,right Weight) uint: left.value+right.value
main() uses io:
 print_u(combine(Weight{value=1},Weight{value=2},Weight{value=3},Weight{value=4})+pair(Weight{value=5},Weight{value=6}))
`

function checkGroupedParameters(read, preview, style) {
  for (const ending of ['\n', '\r\n']) {
    const source = grouped.replaceAll('\n', ending)
    const { sites, ...view } = read(source, style)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, style), view)
    const header = text.slice(text.indexOf('combine('), text.indexOf('lighter.value'))
    if (style === 3) assert.match(header, /lighter, \/\/ first input\n\s+middle,\n\s+heavier Weight,/)
    else assert.match(header, /lighter: Weight,[^\n]*\n\s+middle: Weight,\n\s+heavier: Weight,/)
    if (style === 3) assert.match(text, /func pair\(left, right Weight\)/)
    else assert.match(text, /pair\(left: Weight, right: Weight\)/)
    for (const name of ['lighter', 'middle', 'heavier', 'extra', 'left,right', 'right Weight']) {
      const start = source.indexOf(name)
      assert.equal(sites.filter(site => site.start === start).length, 1, name)
    }
    for (const prefix of ['heavier ', 'extra ', 'right ']) {
      const start = source.indexOf(prefix) + prefix.length
      const links = sites.filter(site => site.start === start)
      assert.equal(links.length, 1, prefix)
      assert.equal(links[0].value, 'Weight')
      const row = text.slice(0, links[0].at).split('\n').length - 1
      assert.equal(lines[row], source.slice(0, start).split('\n').length, prefix)
    }
  }
}
