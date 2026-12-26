const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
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
}
