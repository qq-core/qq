const assert = require('node:assert/strict')

function checkBinaryRows(read, preview, style) {
  const fixture = `check(first,second,third,last bool) bool:
 hit=(
  first&&second|| // short circuit
  // fallback
  third&&
  last
 )
 hit
packbits(a,b,c,delta uint) uint:
 x=(
  (a & 15) | (b << 4)
  | (c << 8) // high byte λ
  | (delta << 16)
 )
 y=(b +
  c *
  delta)
 x^y
bounded(left,limit,actual,expected uint) bool:
 return ( // first operand
  left+1 < limit &&
  actual ==
  expected
 )
negated(first,second bool) bool:
 (first &&
 !second)
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    const row = (s, at) => s.slice(0, at).split('\n').length
    const tokens = ['first&&', 'second||', 'third&&', 'last', 'a &', 'b <<', 'c <<', 'delta <<', 'c *', 'delta)',
      'left+1', 'limit &&', 'actual ==', 'expected', 'first &&', 'second)']
    for (const token of tokens) {
      const from = source.lastIndexOf(token)
      const hits = sites.filter(s => s.start === from)
      assert.equal(hits.length, 1, token)
      assert.equal(view.lines[row(view.text, hits[0].at) - 1], row(source, from), token)
    }
    for (const comment of ['short circuit', 'fallback', 'high byte λ', 'first operand']) {
      const at = view.text.indexOf(comment)
      assert.equal(view.text.split(comment).length, 2, view.text)
      assert.equal(view.lines[row(view.text, at) - 1], row(source, source.indexOf(comment)), comment)
    }
  }
}

module.exports = function (read, preview, style) {
  checkBinaryRows(read, preview, style)
  const source = String.raw`import std/str as text
number() uint: 0x1f+1_024+0b1000
value() str: "\xc3\xa9 🐈"
raw() str: "é\xff"
test_name(strings str,s str) bool: text.contains(s,strings)
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed)
  assert.deepEqual(preview(source, style), view)
  const words = [
    ['0x1f', '31'], ['1_024', '1024'], ['0b1000', '8'],
    ['"\\xc3\\xa9 🐈"', '"é 🐈"'], ['"é\\xff"', '"\\xc3\\xa9\\xff"']
  ]
  if (style === 3) words.push(['text', 'strings1'])
  for (const [original, rendered] of words) {
    const index = source.lastIndexOf(original)
    const site = sites.find(s => s.start === index)
    assert.equal(site?.sourceValue, original)
    assert.equal(site.value, rendered)
    assert.equal(view.text.slice(site.at, site.at + rendered.length), rendered)
    const row = view.text.slice(0, site.at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, index).split('\n').length)
  }
  assert.ok(!sites.some(s => s.sourceValue === 'text' && s.start === source.indexOf('text')))
  checkRangeRows(read, preview, style)
}

function checkRangeRows(read, preview, style) {
  const src = `step(x uint) uint: x
end(p *uint) uint { *p=4; 5 }
run() uint:
  start uint=1
  total uint=0
  for i in (
    start // lower bound
  )..(
    end(&start) // upper bound
  ) if (
    i>1 // filter
  ):
    total=total*10+i
  for j in (
    total // direct start
  )..(
    25 // direct end
  ):
    total+=j
  for k..(
    step(3) // shorthand end
  ):
    total+=k
  total
`
  const result = read(src, style)
  const { text, sites, lines, ...flags } = result
  assert.ok(!flags.mixed && !flags.paused, text)
  assert.deepEqual(preview(src, style), { text, lines, ...flags })
  assert.deepEqual(read(src, style), result)
  const line = (s, offset) => s.slice(0, offset).split('\n').length
  for (const token of ['start // lower', 'end(&start', 'i>1', 'total // direct', '25 // direct', 'step(3']) {
    const start = src.indexOf(token)
    const matches = sites.filter(s => s.start === start)
    assert.equal(matches.length, 1, token)
    assert.equal(lines[line(text, matches[0].at) - 1], line(src, start), token)
  }
  for (const name of ['i', 'j', 'k']) {
    const start = src.indexOf('for ' + name) + 4
    assert.equal(sites.filter(s => s.start === start).length, 1, name)
  }
  for (const comment of ['lower bound', 'upper bound', 'filter', 'direct start', 'direct end', 'shorthand end']) {
    assert.equal(text.split(comment).length, 2)
  }

  if (style === 3) {
    const ordered = [
      /for i := range rangeFrom\(func\(\) \(uint, uint\) \{[\s\S]*?/.source,
      /(qq_start\w*) := uint\(start\)[\s\S]*?return \1, uint\(end\(&start\)\)/.source
    ]
    assert.match(text, new RegExp(ordered.join('')))
  }
}
