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
  checkGroupedParameters(read, preview, style)
  if (style === 3) {
    assert.match(view.text, /scale uint, \/\/ multiplier\n\s*\/\/ default scale = 1/)
    assert.match(view.text, /bias uint, \/\/ default bias = 3/)
    assert.match(view.text, /\/\/ default scale =\n\s*\/\/ 2 \+ 1/)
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
