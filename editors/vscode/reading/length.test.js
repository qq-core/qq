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

  const shadowed = project(`struct Count: len uint
measure(x str, opt ?Count) uint:
 a=x
 if x=opt: return a.len+x.len
 0
`)
  assert.match(shadowed.text, [
    /return byte_len\(a\) \+ qq_option\d+\.len/,
    /return byteLength\(a\) \+ x\.len/,
    /return len\(a\) \+ x\.len/
  ][style - 1])

  const optionalText = project(`import std/os
count(change bool) uint uses io:
 value=os.arg_at(0)
 if change: value=os.arg_at(1)
 if s=value: return s.len
 0
width() uint uses io:
 let label=os.arg_at(1) else: return 0
 label.len
`)
  assert.match(optionalText.text, [
    /return byte_len\(qq_option\d+\)/, /return byteLength\(s\)/, /return uint\(len\(s\)\)/
  ][style - 1])
  assert.ok(optionalText.text.includes(['byte_len(label)', 'byteLength(label)', 'uint(len(label))'][style - 1]),
    optionalText.text)

  const fieldReads = project(`import std/alloc as storage
import std/map: StrMap
size(data []byte) uint uses mem:
 a=storage.fixed<byte>(data)
 a.len=0
 a.len
entries(m *StrMap) uint: m.len
`)
  assert.match(fieldReads.text, /a\.len = 0\s+return a\.len\b/)
  assert.match(fieldReads.text, /return m\.len\b/)

  const bufferSlice = project(`import std/str as s
count(a const *s.Buf) uint: a[1..].len
word(a const *s.Buf) uint: a.as_str()[1..].len
`)
  assert.ok(bufferSlice.text.includes(['len(a[1:])', 'view(a, 1).length', 'uint(len(a[1:]))'][style - 1]),
    bufferSlice.text)
  if (style !== 3) assert.match(bufferSlice.text, /(?:byte_len|byteLength)\(view\(a\.as_str\(\), 1\)\)/)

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
  const lengths = style === 2 ? 'arr.length + data.length' : 'len(arr) + len(data)'
  assert.ok(bytes.text.includes(helper + '(b) + ' + lengths), bytes.text)
  if (style !== 3) {
    assert.ok(bytes.text.includes(helper + '(view("🐈", 0, 2))'), bytes.text)
    assert.ok(bytes.text.includes(helper + '(view(view(s, 1), 0, 2))'), bytes.text)
    assert.ok(bytes.text.includes('qq.' + helper + '(s)'), bytes.text)
    assert.doesNotMatch(bytes.text, /\.encode\(|TextEncoder|Buffer\.byteLength/)
  }
  const checkLengths = (src, result) => {
    for (const hit of src.matchAll(/\.len\b/g)) {
      const site = result.sites.find(s => s.start === hit.index + 1)
      assert.equal(site?.sourceValue ?? site?.value, 'len', hit.index)
      assert.equal(result.lines[result.text.slice(0, site.at).split('\n').length - 1],
        src.slice(0, hit.index).split('\n').length)
    }
  }
  checkLengths(strings, bytes)

  const globals = `struct Meter: len int
struct Config: reading Meter,text str
Config.value() Meter: reading
Config.word() str: text
mut current Config
field() int uses state: current.reading.len
call() int uses state: current.value().len
size() uint uses state: current.word().len
text() uint uses state: current.text.len
struct Local: reading []byte,text Meter
other(current Local) uint: current.reading.len
own(current Local) int: current.text.len
struct View: current Local
View.local() uint: current.reading.len
View.own() int: current.text.len
`
  const fields = project(globals)
  checkLengths(globals, fields)
  for (const receiver of ['current.reading', 'current.value()', 'current.text',
    (style === 2 ? 'this' : 'self') + '.current.text']) {
    assert.ok(fields.text.includes('return ' + receiver + '.len'), fields.text)
  }
  for (const value of ['current.word()', 'current.text']) {
    assert.ok(fields.text.includes(helper + '(' + value + ')'), fields.text)
  }
  for (const value of ['current.reading', (style === 2 ? 'this' : 'self') + '.current.reading']) {
    assert.ok(fields.text.includes(style === 2 ? value + '.length' : 'len(' + value + ')'), fields.text)
  }
  // A generic selector can mean a record field in one call and a count in another.
  for (const call of ['size(Span{len=9})', 'size<Span>(row)']) {
    const source = `struct Span: len uint
size<T>(x T) uint: x.len
both(row Span, data []byte) uint: ${call}+size(data)
`
    const view = read(source, style)
    const fast = preview(source, style)
    assert.ok(view.mixed && !view.paused, view.text)
    assert.equal(view.text, fast.text)
    assert.deepEqual(view.lines, fast.lines)
    assert.match(view.text, /qq \| size<T>/)
    assert.match(view.text, /return size/)
  }

  const prelude = project('size<T>(dst *Buf, x T) uint: dst.len\n')
  assert.ok(prelude.text.includes(helper + '(dst)'), prelude.text)
  const local = project('struct Buf: len int\nsize<T>(dst *Buf, x T) int: dst.len\n')
  assert.ok(local.text.includes('return dst.len'), local.text)

  const indexed = project('count<T>(rows *[]str) uint uses mem: rows[0].len\n')
  const sliceLength = style === 2 ? 'rows[0].length' : 'len(rows[0])'
  assert.ok(indexed.text.includes(sliceLength), indexed.text)

  const choice = project(`width(c byte, attr bool) uint:
 rep=match c:
  'A': "λ"
  _: if attr: "🚲" else: ""
 rep.len
`)
  assert.ok(choice.text.includes(helper + '(rep)'), choice.text)

  const events = project(`import std/window
bytes(w const *window.Window) uint:
 e=w.events()
 s=e.text_str()
 n=0
 for b in s: n+=b as uint
 n+s.len+w.events().text_str().len
`)
  assert.ok(events.text.includes(helper + '(s)'), events.text)
  assert.ok(events.text.includes(helper + '(w.events().text_str())'), events.text)
  if (style === 3) assert.match(events.text, /range \[\]byte\(s\)/)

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

  const numbers = `import std/math
floating(xs []f64) f64:
 if xs[0] < -1 {} else {return xs[0] / -2}
 0
unordered() f64:
 if math.nan() < -1 {} else {return math.nan() / -2}
 0
whole(ns []int) int:
 if ns[0] < -1 {} else {return ns[0] / -2}
 0
literal() int: -5 / 2
mixed(x f64) f64: x + (-5 / 2)
half<T>(x T) T: x / -2
`
  const numeric = project(numbers).text
  assert.match(numeric, /return x \+ -5 *\/ *2/)
  if (style !== 3) assert.match(numeric, /return qq\.div\(x, -2\)/)
  // For NaN, both < and >= are false. Only negating < reaches the else arm.
  assert.match(numeric, /(?:not |!)\(?xs\[0\] < -1/)
  assert.match(numeric, /(?:not |!)\(?math\.nan\(\) < -1/)
  assert.match(numeric, /return xs\[0\] \/ -2/)
  if (style !== 3) assert.match(numeric, /return qq\.div\(math\.nan\(\), -2\)/)
  assert.match(numeric, /ns\[0\] >= -1/)
  assert.match(numeric, [/trunc_div\(ns\[0\], -2\)/, /Math\.trunc\(ns\[0\] \/ -2\)/, /ns\[0\] \/ -2/][style - 1])
  assert.match(numeric, [/trunc_div\(-5, 2\)/, /Math\.trunc\(-5 \/ 2\)/, /-5 \/ 2/][style - 1])
}
