const assert = require('node:assert/strict')

module.exports = function (read, preview, style) {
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
  for (const match of source.matchAll(/\blen\b/g)) word('len', style === 2 ? 'length' : 'len', match.index)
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
  assert.ok(receiver.text.includes(style === 2 ? 'self.length' : 'len(self)'), receiver.text)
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
  if (style !== 2) return
  assert.match(view.text, /return self\.length/)
  const fields = read('struct Bag: self str\nread(use b *Bag) uint: self.len\n', style)
  assert.match(fields.text, /return b\.self\.length/)
  const shadow = read('struct Bag: len int\nBag.probe(self str) uint: self.len\n', style)
  assert.match(shadow.text, /return self\.length/)
  const scoped = read(`struct Counts: count uint
struct Bag: items uint
Bag.read(c Counts) uint:
 with c
 self.items+count
`, style)
  assert.match(scoped.text, /this\.items/)
}
