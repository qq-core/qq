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
  assert.match(text, [/return len\(x\)/, /return x\.length/, /return uint\(len\(x\)\)/][style - 1])
  assert.match(text, [
    /m\.len\(\) \+ byte_len\(s\) \+ len\(b\)/,
    /m\.len\(\) \+ byteLength\(s\) \+ b\.length/,
    /m\.len\(\) \+ len\(s\) \+ len\(b\)/
  ][style - 1])
  if (style === 1) assert.match(text, /return trunc_div\(self\.len, 2\)/)
  if (style === 3) {
    assert.match(text, /func label\(a Slot\[str\]\) str /)
    assert.match(text, /func via\(s str\) str /)
    assert.match(text, /func alias\(a Mark\) int /)
    const lengths = project(`size(data []byte): data[1..].len
get(s str) str: s
early(s str) uint: return get(s).len
checked(s str) uint!empty:
 if s.len==0: fail empty
 s.len
signed(s str) int: s.len as int
struct Stats: len uint
field(a Stats) uint: a.len
shadow(s str,len uint) uint: s.len
cast(s str,uint uint) uint: s.len
`)
    assert.match(lengths.text, /func size\(data \[\]byte\) uint \{\s+return uint\(len\(data\[1:\]\)\)/)
    for (const value of ['uint(len(get(s)))', 'uint(len(s)), nil', 'int(len(s))', 'a.len', 'uint(qq.len(s))', 'qq.uint(len(s))']) {
      assert.ok(lengths.text.includes('return ' + value), lengths.text)
    }
    assert.match(lengths.text, /if len\(s\) == 0/)
    for (const site of lengths.sites) assert.ok(!lengths.text.startsWith('uint(', site.at))
  }
  const member = source.indexOf('len/=')
  const write = sites.find(s => s.start === member)
  assert.equal(write?.value, 'len')
  assert.equal(text.slice(write.at - 2, write.at + 3), 'a.len')

  const strings = String.raw`import std/str
literal() uint: "é🐈".len
ascii() uint: "plain".len
raw() uint: "\xff".len
mixed() uint: "é\xff".len
partial() uint: "🐈"[..2].len
alias(s str) uint:
 a=s
 b=a
 b.len
early(opt ?str) uint:
 kept=opt else return 0
 kept.len
command() uint uses io: arg(0).len
sliced(s str) uint: s[1..][..2].len
coerced(data const []byte) uint:
 value str=data
 value.len
shadow(byte_len,byteLength uint,s str) uint: byte_len+byteLength+s.len
native(b const *str.Buf,arr byte[3],data bytes) uint: b.len+arr.len+data.len
`
  const bytes = project(strings)
  const helper = ['byte_len', 'byteLength', 'len'][style - 1]
  for (const literal of ['"é🐈"', '"\\xff"', '"\\xc3\\xa9\\xff"', 'b', 'value', 'kept', 'arg(0)']) {
    const count = helper + '(' + literal + ')'
    assert.ok(bytes.text.includes('return ' + (style === 3 ? 'uint(' + count + ')' : count)), bytes.text)
  }
  assert.ok(bytes.text.includes(style === 2 ? '"plain".length' : 'len("plain")'), bytes.text)
  assert.ok(bytes.text.includes(style === 2 ? 'b.length + arr.length + data.length' : 'len(b) + len(arr) + len(data)'), bytes.text)
  if (style !== 3) {
    assert.ok(bytes.text.includes(helper + '(view("🐈", 0, 2))'), bytes.text)
    assert.ok(bytes.text.includes(helper + '(view(view(s, 1), 0, 2))'), bytes.text)
    assert.ok(bytes.text.includes('qq.' + helper + '(s)'), bytes.text)
    assert.doesNotMatch(bytes.text, /\.encode\(|TextEncoder|Buffer\.byteLength/)
  }
  for (const hit of strings.matchAll(/\.len\b/g)) {
    const site = bytes.sites.find(s => s.start === hit.index + 1)
    assert.equal(site?.sourceValue ?? site?.value, 'len', hit.index)
    assert.equal(bytes.lines[bytes.text.slice(0, site.at).split('\n').length - 1], strings.slice(0, hit.index).split('\n').length)
  }
  const typed = project(`size(s str) uint: s.len
struct Name: label str
Name.size() uint: self.label.len
count<str>(s str) uint: s.len
identity<str>(s str) str: s
getter(s []byte) uint: identity(s).len
struct Slot<str>: item str
probe(s Slot<[]byte>) uint: s.item.len
struct Box: name Name
shadow<Box>(box Box) uint: box.name.label.len
`)
  if (style !== 3) {
    assert.equal(typed.text.split(helper + '(').length, 3, typed.text)
    assert.ok(typed.text.includes(helper + '(s)'), typed.text)
    assert.ok(typed.text.includes(helper + (style === 2 ? '(this.label)' : '(self.label)')), typed.text)
  }
  assert.match(project('struct str: len uint\ncount(a str) uint: a.len\n').text, /return a\.len\b/)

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

  // Type zero names the first explicit annotation in this file.
  const firstType = `flag():
 cfg Box=make_box()
 cfg.len
struct Box: len bool
make_box(): Box{len:true}
`
  const first = project(firstType)
  assert.match(first.text, /return cfg\.len\b/)
  if (style === 3) assert.match(first.text, /^func flag\(\) bool /)
  const field = firstType.indexOf('cfg.len') + 'cfg.'.length
  const exact = first.sites.filter(s => s.start === field)
  assert.equal(exact.length, 1)
  assert.ok(exact[0].symbol && exact[0].value === 'len')
  assert.equal(first.lines[first.text.slice(0, exact[0].at).split('\n').length - 1], 3)
}
