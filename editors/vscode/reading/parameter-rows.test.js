const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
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
  if (style === 3) {
    assert.match(view.text, /scale uint, \/\/ multiplier\n\s*\/\/ default scale = 1/)
    assert.match(view.text, /bias uint, \/\/ default bias = 3/)
    assert.match(view.text, /\/\/ default scale =\n\s*\/\/ 2 \+ 1/)
  }
}
