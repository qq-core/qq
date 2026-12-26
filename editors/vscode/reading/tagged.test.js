const assert = require('node:assert/strict')

module.exports = function checkTagged(read, style) {
  const once = `enum Direction:
 North
 South
const LIMIT=3
struct Point: value uint
_pick(ok bool) Point!missing:
 if !ok: fail missing
 Point{1}
_label(code uint) uint:
 match code:
  LIMIT: 1
  _: 2
`
  const links = read(once, style)
  assert.ok(!links.mixed && !links.paused, links.text)
  // Repeated types and guard expressions should leave the original link intact.
  for (const token of ['Direction', 'Point!missing', 'code:\n']) {
    const start = once.indexOf(token)
    const sites = links.sites.filter(s => s.start === start)
    assert.equal(sites.length, 1, token)
    const row = links.text.slice(0, sites[0].at).split('\n').length - 1
    assert.equal(links.lines[row], once.slice(0, start).split('\n').length)
  }

  const source = `enum Packet: Empty, Text(str), Point(uint,uint), Moved(byte,uint,uint)
_get(input Packet) Packet: input
_read(input Packet) uint:
 match _get(input):
  .Text(text): text.len
  .Point(x,y) | Packet.Moved(_,y,x): x*100+y
  .Empty: 0
_consume(item Packet) uint:
 match item:
  .Text(item): item.len
  .Point(_,y): y
  .Moved(_,_,y): y
  _: 0
_until(items const []Packet) uint:
 total=0
 for item in items:
  match item:
   .Empty: break
   .Point(x,_): total+=x
   _: continue
 total
_flags(item Packet) bool:
 match item:
  .Empty: true
  _: false
`
  const exchange = read(`enum Item: One(uint), Two(uint)
_exchange() uint:
 a=Item.One(1)
 b=Item.Two(2)
 a=b
 b=a
 x=match a:
  .One(x): x+1
  _: 0
 x
`, style)
  assert.ok(!exchange.paused && !exchange.mixed, exchange.text)
  if (style !== 1) assert.match(exchange.text, /(qq_result\d+) = x \+ 1[\s\S]*x = \1\s+return x/)
  const view = read(source, style)
  const { text, lines, sites } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.equal(text.match(/_get\(input\)/g)?.length, 1)
  assert.equal(text.split('\n').length, lines.length)
  for (const match of source.matchAll(/match (item):/g)) {
    const start = match.index + 6
    const hits = sites.filter(s => s.start === start)
    assert.equal(hits.length, 1, text)
    const row = text.slice(0, hits[0].at).split('\n').length - 1
    assert.equal(lines[row], source.slice(0, start).split('\n').length)
  }
  const token = sites.find(s => s.start === source.indexOf('text)'))
  assert.equal(token?.value, 'text')
  assert.equal(lines[text.slice(0, token.at).split('\n').length - 1], 5)
  if (style === 1) {
    assert.match(text, /match _get\(input\):\s+case Packet\.Text\(text\):/)
    return
  }
  const js = style === 2
  assert.doesNotMatch(text, /case Packet[._]\w+\(/)
  assert.match(text, js ? /switch \((qq_match\d+)\.tag\) \{\s+case Packet\.Text: \{\s+let \[text\] = \1\.payload/ : /switch (qq_match\d+)\.tag \{\s+case Packet_Text:\s+text := \1\.payload\[0\]/)
  assert.match(text, js ? /\[, y, x\] = qq_match\d+\.payload/ : /y, x = (qq_match\d+)\.payload\[1\], \1\.payload\[2\]/)
  assert.match(text, js ? /let \[item\] = qq_match\d+\.payload/ : /item := qq_match\d+\.payload\[0\]/)
  assert.match(text, js ? /if \(item\.tag === Packet\.Empty\) \{\s+break/ : /if item\.tag == Packet_Empty \{\s+break/)
  assert.match(text, js ? /switch \(item\.tag\) \{\s+case Packet\.Empty:/ : /switch item\.tag \{\s+case Packet_Empty:/)
  for (const name of ['Packet', 'Moved']) {
    const start = source.indexOf(name, source.indexOf('|'))
    assert.ok(sites.some(s => s.start === start && s.value === name))
  }
}
