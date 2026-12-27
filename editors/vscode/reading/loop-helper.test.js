const assert = require('node:assert/strict')

const source = `indices() uses io:
  values=[3,4]
  total=0
  for enumerate, value in values:
    total+=enumerate+value
  print_u(total)
exclusive() uses io:
  n=4
  total=0
  for range..n: total+=range
  print_u(total)
closed() uses io:
  n=4
  total=0
  for rangeInclusive..=n: total+=rangeInclusive
  print_u(total)
closed_snake() uses io:
  n=4
  total=0
  for range_inclusive..=n: total+=range_inclusive
  print_u(total)
visible() uses io:
  enumerate=99
  values=[3,4]
  total=0
  for index, value in values: total+=index+value
  print_u(total+enumerate)
main() uses io:
  indices()
  exclusive()
  closed()
  closed_snake()
  visible()
`

function goLiteralBytes(read, preview) {
  const input = String.raw`first() byte:
 for value in (
  // π🌲 before the literal
  "\xff\x80"
 ):
  return value
 0
sum() uint:
 total uint=0
 for position,value in "π🌲"[1..3]:
  total+=position+(value as uint)
 total
shadow(byte uint) uint:
 for _,value in "π🌲": return byte+(value as uint)
 0
ordinary(values []byte) byte:
 for value in values: return value
 0
`
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = input.replaceAll('\n', eol)
    const result = read(source, 3)
    const { sites, ...view } = result
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(view, preview(source, 3))
    assert.deepEqual(result, read(source, 3))
    for (const shape of ['for _, value := range []byte(', 'range []byte("π🌲"[1:3])',
      'position := uint(position)', 'range []uint8("π🌲")', 'for _, value := range values']) {
      assert.ok(view.text.includes(shape), view.text)
    }
    const synthetic = view.text.indexOf('position := uint(position)')
    const key = source.indexOf('position,value')
    assert.equal(view.lines[row(view.text, synthetic) - 1], row(source, key), view.text)
    assert.ok(!sites.some(site => site.at >= synthetic && site.at < synthetic + 'position := uint(position)'.length))
    for (const [offset, spelling] of [[key, 'position'], [key + 'position,'.length, 'value'],
      [source.indexOf('for value') + 4, 'value'], [source.indexOf('"\\xff\\x80"'), '"\\xff\\x80"']]) {
      const links = sites.filter(site => site.start === offset)
      assert.deepEqual(links.map(site => site.sourceValue ?? site.value), [spelling], view.text)
      assert.equal(view.lines[row(view.text, links[0].at) - 1], row(source, offset), view.text)
    }
  }
}

module.exports = function checkLoopHelper(read, preview, style) {
  if (style === 3) return goLiteralBytes(read, preview)
  const result = read(source, style)
  const { sites, ...view } = result
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  assert.deepEqual(read(source, style), result)

  const shapes = style === 1
    ? ['for enumerate, value in qq.enumerate(values):',
      'for range in qq.range(n):',
      'for range_inclusive in qq.range_inclusive(0, n):',
      'for index, value in qq.enumerate(values):']
    : ['for (const range of qq.range(0, n))',
      'for (const rangeInclusive of qq.rangeInclusive(0, n))']
  for (const shape of shapes) assert.ok(view.text.includes(shape), view.text)

  const line = (text, offset) => text.slice(0, offset).split('\n').length
  for (const [name, suffix] of [['enumerate', ','], ['range', '..'],
    ['rangeInclusive', '..'], ['range_inclusive', '..'], ['index', ',']]) {
    const start = source.indexOf('for ' + name + suffix) + 4
    const matches = sites.filter(site => site.start === start)
    assert.equal(matches.length, 1, name)
    const [site] = matches
    assert.ok(site.symbol && site.value === name)
    assert.equal(view.lines[line(view.text, site.at) - 1], line(source, start))
  }

  if (style === 2) {
    const range = (a, b) => Array.from({ length: b - a }, (_, i) => a + i)
    const rangeInclusive = (a, b) => range(a, b + 1)
    const values = []
    new Function('print_u', 'qq', 'rangeInclusive', view.text + '\nmain()')(
      value => values.push(value), { range, rangeInclusive }, rangeInclusive)
    assert.deepEqual(values, [8, 6, 10, 10, 107])
  }
}
