const assert = require('node:assert/strict')

function vectorFields(read, preview, style) {
  const src = `import std/vec
struct Rows: ids vec.Vec<uint>
struct Sink: total uint
Sink.push(n uint): total+=n*2
struct Batch: ids Sink
add(r *Rows,n uint) uses alloc:
 r.ids.push(n)
shadow(r *Rows,append uint) uses alloc:
 r.ids.push(append)
choose(r *Rows) *Rows uses io:
 print_u(1)
 r
main() uses alloc io:
 r=Rows{}
 add(&r,6)
 r.ids.push(9)
 shadow(&r,7)
 choose(&r).ids.push(8)
 b=Batch{}
 b.ids.push(9)
 print_u(r.ids.len)
 print_u(r.ids[1])
 print_u(r.ids[3])
 print_u(b.ids.total)
`
  const { sites, ...view } = read(src, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.deepEqual(preview(src, style), view)
  const generic = read(`struct Rows: ids Vec<uint>
struct Sink: count uint
Sink.push(n uint): count+=n*2
struct Other: ids Sink
identity<Rows>(x Rows) Rows: x
record():
 r=identity(Other{})
 copy=r
 copy.ids.push(9)
`, style)
  assert.ok(!generic.mixed && generic.text.includes('copy.ids.push(9)'), generic.text)
  const genericAppend = read(`add<append>(value uint) uint uses alloc:
 ids Vec<uint>=[value]
 ids.push(2)
 ids.len
`, style)
  assert.ok(!genericAppend.paused && !genericAppend.mixed, genericAppend.text)
  assert.ok(genericAppend.text.includes(style === 1 ? 'ids.append(2)' : 'ids.push(2)'), genericAppend.text)
  const native = ['r.ids.append(n)', 'r.ids.push(n)', 'r.ids = append(r.ids, n)'][style - 1]
  assert.ok(text.includes(native), text)
  assert.ok(text.includes(style === 1 ? 'r.ids.append(append)' : 'r.ids.push(append)'), text)
  assert.ok(text.includes('b.ids.push(9)'), text)
  assert.equal(text.split('choose(').length, 3, text)
  for (const call of ['push(n)', 'push(9)']) {
    const pos = src.indexOf(call)
    const linked = sites.filter(s => s.start === pos)
    assert.equal(linked.length, 1, text)
    const site = linked[0]
    assert.equal(site.value, style === 2 ? 'push' : 'append')
    const row = text.slice(0, site.at).split('\n').length - 1
    assert.equal(lines[row], src.slice(0, pos).split('\n').length)
    assert.equal(sites.filter(s => s.start === pos - 4).length, 1)
  }
}

function vectorPushRows(read, preview, style) {
  const input = `step(n uint) uint: n+1
demo() uint uses alloc:
 ids Vec<uint>=[1]
 ids.push(
  // 🌲 argument
  step(6)
 )
 ids[1]
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const source of [input, input.replaceAll('\n', '\r\n')]) {
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    const start = source.lastIndexOf('step(')
    const links = sites.filter(s => s.start === start)
    assert.deepEqual(links.map(s => s.value), ['step'], view.text)
    assert.equal(view.lines[row(view.text, links[0].at) - 1], row(source, start), view.text)
    if (style === 3) assert.match(view.text, /ids = append\(ids,\n\s*\/\/ 🌲 argument\n\s*step\(6\),\n\s*\)/)
  }
}

function receiverVectorFields(read, preview, style) {
  const input = `struct Service: id uint
struct Report: groups Vec<Service>
Report.add(n uint) uses alloc:
 groups.push(
  // 🌲 field argument
  Service{n}
 )
Report.add_explicit(groups uint,n uint) uses alloc:
 self.groups.push(Service{n+groups})
Report.add_append(append uint) uses alloc:
 groups.push(Service{append})
struct Sink: total uint
Sink.push(n uint): total+=n*2
struct Batch: groups Sink
Batch.add(n uint):
 groups.push(n)
Report.add_other(groups *Sink,n uint):
 groups.push(n+1)
`
  const [prefix, shadowed] = [
    ['self.groups.append(', 'self.groups.append(Service(append))'],
    ['this.groups.push(', 'this.groups.push(new Service(append))'],
    ['self.groups = append(self.groups,', 'self.groups.push(Service{append})'],
  ][style - 1]
  const receiver = style === 2 ? 'this' : 'self'
  const methods = [prefix, prefix, shadowed, `${receiver}.groups.push(n)`, 'groups.push(n + 1)']
  for (const eol of ['\n', '\r\n']) {
    const source = input.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    const calls = [...source.matchAll(/groups\.push\(/g)]
    assert.equal(calls.length, methods.length)
    for (const [i, {index}] of calls.entries()) {
      const rewritten = style === 1 && i < 3 || style === 3 && i < 2
      const token = rewritten ? 'append' : 'push'
      const method = sites.filter(s => s.start === index + 'groups.'.length)
      const field = sites.filter(s => s.start === index)
      assert.deepEqual(method.map(s => s.value), [token], view.text)
      assert.deepEqual(field.map(s => s.value), ['groups'], view.text)
      assert.equal(method[0].sourceValue ?? method[0].value, 'push')
      const row = view.text.slice(0, method[0].at).split('\n').length - 1
      assert.equal(view.lines[row], source.slice(0, index).split('\n').length)
      assert.ok(view.text.split('\n')[row].includes(methods[i]), view.text)
    }
  }
  const local = `struct Report: groups Vec<uint>
Report.add(n uint): groups.push(n)
struct Vec<T>: total uint
Vec<T>.push(n uint): total+=n*2
`
  const imported = [
    ['import std/vec as lists', 'lists.Vec'],
    ['import std/vec: Vec', 'Vec'],
    ['import std/vec.*', 'Vec'],
  ].map(([directive, type]) => `${directive}
struct Report: groups ${type}<uint>
Report.add(n uint): groups.push(n)
`)
  for (const source of [local, ...imported]) {
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    assert.ok(view.text.includes(`${receiver}.groups.push(n)`), view.text)
    const start = source.indexOf('push(n)')
    const links = sites.filter(s => s.start === start)
    assert.deepEqual(links.map(s => s.value), ['push'], view.text)
    assert.equal(links[0].sourceValue ?? links[0].value, 'push')
    const row = view.text.slice(0, links[0].at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, start).split('\n').length)
  }
}

function rawInterpolation(read, preview, style) {
  const fixture = String.raw`import std/str
report(name str,n uint) uint uses alloc io:
 value=trust:
  if n>0: return n
  0
 print_line(f"🌲 {{literal}} {str.count(name,
  \"x\")+0x20:04x}/{if true: value else: n}/{f"{value}"}")
 print_line(r"🌧 start
  still text 🌲
end")
 print_line(f"{r\"🌊 start
  still text 🐈
end\"}")
 value
`

  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, style), view)
    const start = source.indexOf('🌲')
    const end = source.indexOf(eol + ' print_line(r"', start)
    const tokens = [
      ['str.count', 'str'], ['count(name', 'count'], ['name,', 'name'],
      [String.raw`\"x\"`, String.raw`\"x\"`], ['0x20', '0x20'],
      ['true:', 'true'], ['value else', 'value'], ['n}/{', 'n'], ['value}"', 'value']
    ].map(([marker, token]) => [source.indexOf(marker, start), token])
    const links = sites.filter(site => site.start >= start && site.start < end)
    assert.deepEqual(links.map(({ start, value }) => [start, value]), tokens, view.text)
    for (const site of links) {
      assert.equal(view.lines[row(view.text, site.at) - 1], row(source, site.start))
      assert.equal(view.text.slice(site.at, site.at + site.value.length), site.value)
    }
    for (const [start, close] of [['r"🌧', 'end"'], [String.raw`r\"🌊`, String.raw`end\"`]]) {
      const rawStart = source.indexOf(start)
      const rawEnd = source.indexOf(close, rawStart) + close.length
      const literal = sites.find(site => site.start === rawStart)
      const authored = source.slice(rawStart, rawEnd)
      const prefix = style === 1 ? '# qq | ' : '// qq | '
      const rendered = authored.replaceAll(eol, '\n' + prefix)
      assert.equal(literal?.sourceValue, authored, view.text)
      assert.equal(literal.value, rendered)
      assert.equal(view.text.slice(literal.at, literal.at + rendered.length), rendered)
      assert.equal(view.lines[row(view.text, literal.at) - 1], row(source, rawStart))
      assert.equal(view.lines[row(view.text, literal.at + rendered.length - 1) - 1], row(source, rawEnd - 1))
    }
  }
}

module.exports = function (read, preview, style) {
  rawInterpolation(read, preview, style)
  vectorFields(read, preview, style)
  vectorPushRows(read, preview, style)
  receiverVectorFields(read, preview, style)
  const source = `import std/str
import std/vec
struct Bag: items uint
Bag.has(s,n str) bool uses alloc:
 vals=vec.new<uint>()
 vals.push(s.len)
 !str.contains(s,n)&&self.items>items
probe(self str) uint: self.len
phrase(s str) bool: str.ends_with(s,"🌲")||str.starts_with(s,"𝄞")
badge(s str) str.Buf uses alloc: f"🔥 {s.len:04x}"
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  const word = (token, rendered, start = source.indexOf(token)) => {
    const hits = sites.filter(s => s.start === start)
    assert.equal(hits.length, 1, [token, start, view.text].join('\n'))
    const hit = hits[0]
    assert.equal(hit.sourceValue ?? hit.value, token)
    assert.equal(hit.value, rendered)
    assert.equal(view.text.slice(hit.at, hit.at + rendered.length), rendered)
    const row = view.text.slice(0, hit.at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, start).split('\n').length)
  }
  word('push', style === 2 ? 'push' : 'append')
  word('contains', ['in', 'includes', 'Contains'][style - 1])
  word('ends_with', ['endswith', 'endsWith', 'HasSuffix'][style - 1])
  word('starts_with', ['startswith', 'startsWith', 'HasPrefix'][style - 1])
  word('self', style === 2 ? 'this' : 'self')
  word('self', 'self', source.lastIndexOf('self'))
  const length = ['byte_len', 'byteLength', 'len'][style - 1]
  for (const match of source.matchAll(/\blen\b/g)) word('len', length, match.index)
  for (let i = 1; i < sites.length; i++) assert.ok(sites[i - 1].at + sites[i - 1].value.length <= sites[i].at)
  const collision = `struct Box: self uint
Box.peek() uint: self.self
struct Item: quantity uint
Item.count(self str,self1 uint) uint: quantity+self.len+self1
`
  const receiver = read(collision, style)
  assert.ok(receiver.text.includes(style === 2 ? 'return this.self' : 'return self.self'), receiver.text)
  const prefix = style === 2 ? 'this' : 'self2'
  assert.ok(receiver.text.includes(prefix + '.quantity'), receiver.text)
  assert.ok(receiver.text.includes(length + '(self)'), receiver.text)
  const param = receiver.sites.find(s => s.start === collision.lastIndexOf('self1'))
  assert.equal(param?.at, receiver.text.lastIndexOf('self1'))
  const raw = `compute(n uint) uint:
 value=trust:
  if n>0: return n
  0
 value
`
  const kept = read(raw, style)
  assert.ok(kept.mixed)
  const last = kept.sites.find(s => s.start === raw.lastIndexOf('value'))
  assert.equal(last?.at, kept.text.lastIndexOf('value'))
  assert.equal(kept.lines[kept.text.slice(0, last.at).split('\n').length - 1], 5)
  assert.ok(!kept.sites.some(s => s.value === 'qq'))
  checkLiteralIndexes(read, preview, style)
  if (style !== 2) return
  assert.match(view.text, /return byteLength\(self\)/)
  const fields = read('struct Bag: self str\nread(use b *Bag) uint: self.len\n', style)
  assert.match(fields.text, /return byteLength\(b\.self\)/)
  const shadow = read('struct Bag: len int\nBag.probe(self str) uint: self.len\n', style)
  assert.match(shadow.text, /return byteLength\(self\)/)
  const scoped = read(`struct Counts: count uint
struct Bag: items uint
Bag.read(c Counts) uint:
 with c
 self.items+count
`, style)
  assert.match(scoped.text, /this\.items/)
}

function checkLiteralIndexes(read, preview, style) {
  const source = String.raw`utf8() byte: "π🌲"[
 // index uses a byte offset
 1
]
ascii() byte: "abc"[1]
raw() byte: "é\xff"[2]
checked(i uint) byte: "π🌲"[i]
optional(i uint) ?byte: "é\xff"?[i]
shadow(TextEncoder,globalThis uint) uint: TextEncoder+globalThis+("π"[0] as uint)
global_encoder(TextEncoder uint) uint: TextEncoder+("π"[0] as uint)
nul() byte: "\x001"[1]
multiline() byte: r"π
x"[1]
`
  const literal = [String.raw`b"\xcf\x80\xf0\x9f\x8c\xb2"`, '"π🌲"', '"π🌲"'][style - 1]
  const binary = [String.raw`b"\xc3\xa9\xff"`, '[0xc3, 0xa9, 0xff]', String.raw`"\xc3\xa9\xff"`][style - 1]
  const text = style === 2 ? `new TextEncoder().encode(${literal})` : literal
  const plain = style === 1 ? 'b"abc"' : style === 2 ? 'new TextEncoder().encode("abc")' : '"abc"'
  for (const eol of ['\n', '\r\n']) {
    const input = source.replaceAll('\n', eol)
    const { sites, ...view } = read(input, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(input, style), view)
    assert.ok(view.text.includes(text + '['), view.text)
    assert.ok(view.text.includes(plain + '[1]'), view.text)
    assert.ok(view.text.includes(binary + '[2]'), view.text)
    assert.ok(view.text.includes('get_optional(' + binary + ', i)'), view.text)
    const checked = ['byte_at(' + text + ', i)', 'byteAt(' + text + ', i)', text + '[i]'][style - 1]
    assert.ok(view.text.includes(checked), view.text)
    if (style === 2) {
      assert.ok(view.text.includes('[0xcf, 0x80][0]'), view.text)
      assert.ok(view.text.includes('new globalThis.TextEncoder().encode("π")[0]'), view.text)
    }
    for (const [original, spelling] of [['"π🌲"', literal], [String.raw`"é\xff"`, binary]]) {
      const start = input.indexOf(original)
      const site = sites.find(s => s.start === start)
      assert.equal(site?.value, spelling, view.text)
      assert.equal(site.sourceValue ?? site.value, original)
      assert.equal(view.text.slice(site.at, site.at + site.value.length), spelling)
      const row = view.text.slice(0, site.at).split('\n').length - 1
      assert.equal(view.lines[row], input.slice(0, start).split('\n').length)
    }
    const start = input.indexOf(' 1' + eol) + 1
    const index = sites.find(s => s.start === start)
    assert.equal(index?.value, '1')
    assert.equal(view.lines[view.text.slice(0, index.at).split('\n').length - 1], 3)
    const rawStart = input.indexOf('r"π')
    const rawEnd = input.indexOf('"[1]', rawStart) + 1
    const raw = sites.find(s => s.start === rawStart)
    assert.equal(raw?.sourceValue, input.slice(rawStart, rawEnd), view.text)
    const nul = style === 2 ? 'new TextEncoder().encode("\\x001")[1]' : `${style === 1 ? 'b' : ''}"\\x001"[1]`
    assert.ok(view.text.includes(nul), view.text)
    if (style !== 3) {
      const tail = sites.find(s => s.start === rawEnd + 1)
      assert.equal(tail?.value, '1')
      assert.equal(view.lines[view.text.slice(0, tail.at).split('\n').length - 1], input.split('\n').length - 1)
    }
  }
  if (style !== 3) {
    const collision = read('f(qq,byte_at,byteAt,i uint) byte: "π"[i]\n', style)
    assert.ok(collision.mixed && collision.text.includes('qq | '), collision.text)
  }
}
