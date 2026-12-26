const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
  const project = source => {
    const view = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    const fast = preview(source, style)
    assert.equal(fast.text, view.text)
    assert.deepEqual(fast.lines, view.lines)
    return view
  }
  const source = `struct Mark: len int
Mark.half() int: self.len/2
struct Ratio: len f64
struct Slot<T>: len T
struct Meter: value uint
Meter.len() uint: value
negative(a Mark) bool:
 match a.len { -3..=-1 => true, _ => false }
assign(a *Mark) int:
 a.len/=2
 a.len
divide(r Ratio) f64: r.len/2
label(a Slot<str>): a.len
nested(a Slot<Slot<str>>) str: a.len.len
selected(a []Mark) int: a[0].len
alias(a Mark):
 intermediate=a
 b=intermediate
 b.len
via(s str):
 local=Slot<str>{len=s}
 copy=local.len
 copy
measure<Mark>(x Mark) uint: x.len
count(m Meter,s str,b []byte) uint: m.len()+s.len+b.len
`
  const { text, sites } = project(source)
  assert.match(text, /qq_match\d+ (?:=|:=) a\.len/)
  assert.match(text, /qq_match\d+ >= -3 (?:and|&&) qq_match\d+ <= -1/)
  assert.match(text, /return r\.len \/ 2/)
  assert.match(text, /return a\.len\.len/)
  assert.match(text, /return a\[0\]\.len/)
  assert.match(text, /return b\.len/)
  assert.match(text, style === 2 ? /return x\.length/ : /return len\(x\)/)
  assert.match(text, style === 2 ? /m\.len\(\) \+ s\.length \+ b\.length/ : /m\.len\(\) \+ len\(s\) \+ len\(b\)/)
  if (style === 1) assert.match(text, /return trunc_div\(self\.len, 2\)/)
  if (style === 3) {
    assert.match(text, /func label\(a Slot\[str\]\) str /)
    assert.match(text, /func via\(s str\) str /)
    assert.match(text, /func alias\(a Mark\) int /)
  }
  const member = source.indexOf('len/=')
  const write = sites.find(s => s.start === member)
  assert.equal(write?.value, 'len')
  assert.equal(text.slice(write.at - 2, write.at + 3), 'a.len')

  const keys = `struct Key: class str, len,map uint
full(class str,len,map uint) Key: Key{class=class len=len map=map}
short(class str,len,map uint) Key: Key{=class len map}
mix(n uint) Key: Key{"🚲" len=n map=n}
`
  const literal = project(keys)
  for (const match of keys.matchAll(/Key\{[^}]+\}/g)) {
    const end = match.index + match[0].length
    const actual = literal.sites.filter(s => s.start >= match.index && s.start < end && /^(class|len|map)$/.test(s.value))
    const expected = [...match[0].matchAll(/\b(class|len|map)\b/g)].map(m => match.index + m.index)
    assert.deepEqual(actual.map(s => s.start), expected)
  }
  if (style === 1) assert.match(literal.text, /class_="🚲"/)
}
