const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
  const source = `choose(x uint) uint:
 if x==0: return 6 // first
 // second 🍃

 elif x==1: return 7 // active
 // third
 elif x==2 {}
 elif x==3: return 8
 elif x==4 {}
 // last
 else: return 9
 10
values(x uint) (uint,uint)!bad:
 if x==0: fail bad
 (x,x+1)
score(x uint) uint:
 a,b=values(x) catch {
  bad: (1,2)
  // fallback
  _: (3,4)
 }
 a+b
bind(ok bool,val ?uint) uint:
 if ok: return 8
 // guard
 elif item=val: return item
 // absent
 else: return 4
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  const rows = view.text.split('\n')
  for (const note of ['first', 'second 🍃', 'active', 'third', 'last', 'guard', 'absent', 'fallback']) {
    const i = rows.findIndex(line => line.includes(note))
    assert.equal(view.lines[i], source.slice(0, source.indexOf(note)).split('\n').length, note)
  }
  assert.equal(rows[view.lines.indexOf(4)], '')
  const aligned = new Set()
  for (const { start, at, value } of sites) {
    assert.equal(view.text.slice(at, at + value.length), value)
    const row = view.text.slice(0, at).split('\n').length - 1
    if (view.lines[row] === source.slice(0, start).split('\n').length) aligned.add(start)
  }
  // A quoted error tag retains its own link to the failure.
  const failure = source.indexOf('fail bad') + 'fail '.length
  const hits = sites.filter(s => s.start === failure)
  assert.equal(hits.length, 1, view.text)
  assert.ok(hits[0].symbol && hits[0].value === 'bad')
  const form = ['raise bad', 'throw { tag: "bad"', 'errors.New("bad")'][style - 1]
  assert.equal(hits[0].at, view.text.indexOf(form) + form.indexOf('bad'))
  // Tuple assignments can render the same source names in several branches.
  for (const site of sites) assert.ok(aligned.has(site.start), site.value)
  for (const token of ['x==1', 'x==2', 'x==3', '3,4', 'item=val']) {
    assert.ok(aligned.has(source.indexOf(token)), token)
  }
  if (style === 2) assert.match(view.text, /else if \(x === 4\) \{\}\s+\/\/ last\s+else \{/)
  if (style === 3) {
    assert.match(view.text, /} else if x == 1/)
    assert.match(view.text, /} else if err != nil/)
    assert.match(view.text, /} else if [^\n]*\bval\b/)
  }
}
