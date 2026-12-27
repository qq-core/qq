const assert = require('node:assert/strict')

function numericChoice(read, preview, style) {
  const fixture = `// Inline choices 🧩
take(n uint) uint: n
take_byte(n byte) byte: n
next(n uint) uint: n+5
probe(n uint) uint:
 take(if n==0: 349 else: n)+take(if n==0: next(n) else: 451)
width(n byte) byte: take_byte(if n==0: 255 else: n)
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, style), view)
    const declarations = [...view.text.matchAll(/func\(\) (uint|byte) \{ if /g)]
    assert.deepEqual(declarations.map(m => m[1]), ['uint', 'uint', 'byte'])
    for (const match of declarations) {
      const start = match.index + 'func() '.length
      assert.ok(sites.every(s => s.at < start || s.at >= start + match[1].length), match[0])
    }
    for (const literal of ['349', '451', '255']) {
      const hits = sites.filter(s => s.start === source.indexOf(literal))
      assert.equal(hits.length, 1, literal)
      assert.equal(hits[0].value, literal)
      assert.equal(view.lines[row(view.text, hits[0].at) - 1], row(source, hits[0].start), literal)
    }
    for (const site of sites) {
      assert.equal(view.text.slice(site.at, site.at + site.value.length), site.value)
      assert.equal(view.lines[row(view.text, site.at) - 1], row(source, site.start), site.value)
    }
  }
}

module.exports = function (read, preview, style) {
  const source = `triple(x,y,z uint) uint: x+y+z
score(left,right uint) uint:
 triple( // begin )

  // nested 🏷
  left, // first
  triple(
   right,
   2, 3
  ), // inner )
  z=
   5
 )
pack(a,b,c uint) uint: a*10000+b*100+c
bump(p *uint) uint:
 *p+=1
 *p
ordered(v *uint) uint:
 pack(bump(v),
  bump(v),
  bump(v))
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.mixed && !view.paused, view.text)
  assert.deepEqual(preview(source, style), view)
  const lines = view.text.split('\n')
  for (const note of ['begin )', 'first', 'nested 🏷', 'inner )']) {
    const row = lines.findIndex(line => line.includes(note))
    assert.equal(view.lines[row], source.slice(0, source.indexOf(note)).split('\n').length)
  }
  for (const word of ['left, //', '2', 'z=', '5\n', 'bump(v))']) {
    assert.ok(sites.some(s => s.start === source.indexOf(word)), word)
  }
  for (const site of sites) {
    const row = view.text.slice(0, site.at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, site.start).split('\n').length, site.value)
    assert.equal(view.text.slice(site.at, site.at + site.value.length), site.value)
  }
  assert.equal(lines[view.lines.indexOf(4)], '')
  membershipRows(read, preview, style)
  if (style === 3) literalDefaults(read, preview)
  // A projected inline conditional can print its condition after its true arm.
  if (style !== 3) {
    const branch = `pair(x,y uint) uint: x+y
probe(v ?uint) uint:
 (if x=v: pair(
  x,
  1
 ) else: 2)+1
`
    const choice = read(branch, style)
    const at = choice.sites.find(s => s.start === branch.lastIndexOf('v'))
    assert.ok(at, choice.text)
    assert.equal(choice.lines[choice.text.slice(0, at.at).split('\n').length - 1], 3)
  }
  if (style === 3) {
    assert.match(view.text, /bump\(v\),\s+\)/)
    numericChoice(read, preview, style)
    const next = read(`pair(x,y uint) uint: x+y
probe(x uint) uint:
 if x==0: return 7
 // count values
 elif pair(x,1)>1: return x
 0
`, style)
    assert.match(next.text, /else if pair\(x, 1\) > 1/)
  }
}

function membershipRows(read, preview, style) {
  const input = `pick(code uint) bool:
 code in (3, // first

  // others △
  7,
  11)
reject(code uint) bool:
 if !(code in (
  21,
  39)): return true
 false
single(code uint) bool:
 code in (
  71)
next(p *uint) uint:
 *p+=1
 *p
check(code uint,p *uint) bool:
 code in (next(p),
  next(p))
`
  for (const source of [input, input.replaceAll('\n', '\r\n')]) {
    const { sites, ...view } = read(source, style)
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, style), view)
    const row = (text, at) => text.slice(0, at).split('\n').length
    for (const name of ['7,', '11)', '21,', '39)', '71)', 'next(p))']) {
      const at = source.indexOf(name)
      const site = sites.find(s => s.start === at)
      assert.ok(site, name)
      assert.equal(view.lines[row(view.text, site.at) - 1], row(source, at), name)
    }
    for (const text of ['first', 'others △']) {
      assert.ok(view.text.includes(text), text)
      assert.equal(view.lines[row(view.text, view.text.indexOf(text)) - 1], row(source, source.indexOf(text)))
    }
    assert.equal(view.text.split('\n')[view.lines.indexOf(3)], '')
    for (const site of sites) {
      assert.equal(view.lines[row(view.text, site.at) - 1], row(source, site.start), site.value)
    }
    if (style === 1) assert.match(view.text, /in \(\s+71,\)/)
  }
}

const withDefaults = `// The default literals belong to the declaration 🧷
score(
 seed uint,
 factor uint=3,
 adjustment uint=11,
) uint: seed*factor+adjustment
bias(delta int=-7) int: delta
kind(flag bool=true, marker byte='a') byte: if flag: marker else: 'b'
signedZero(value f64=-0.0) f64: value
floatDefault() f64: signedZero()
localTarget(delta int=29) int: delta
shadow(localTarget fn() int) int: localTarget()
value() int: 37
probe(seed uint) uint:
 score(
  seed, // Keep the argument row
 )+score(seed,4)+score(seed,4,2)
main() uses io:
 print_u(probe(2))
 print_i(bias())
 print_u(kind() as uint)
 print_i(shadow(value))
`

function literalDefaults(read, preview) {
  for (const ending of ['\n', '\r\n']) {
    const source = withDefaults.replaceAll('\n', ending)
    const { sites, ...view } = read(source, 3)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, 3), view)
    assert.match(view.text, /seed,\s*3,\s*11, \/\/ Keep the argument row/)
    assert.match(view.text, /score\(seed,\s*4,\s*11\)/)
    assert.match(view.text, /score\(seed,\s*4,\s*2\)/)
    assert.match(view.text, /bias\(-7\)/)
    assert.match(view.text, /kind\(true, 'a'\)/)
    assert.match(view.text, /return signedZero\(\)/)
    assert.match(view.text, /return localTarget\(\)/)
    for (const word of ['3,', '11,', '7)', 'true,', 'seed, //']) {
      const start = source.indexOf(word)
      const linked = sites.filter(site => site.start === start)
      assert.equal(linked.length, 1, word)
      const row = view.text.slice(0, linked[0].at).split('\n').length - 1
      assert.equal(view.lines[row], source.slice(0, start).split('\n').length, word)
    }
  }
}
