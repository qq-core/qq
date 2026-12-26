const assert = require('node:assert/strict')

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
