const assert = require('node:assert/strict')
const { starts, bound } = require('./reader')

const row = (text, at) => bound(starts(text), start => start > at)

module.exports = function (read, preview) {
  const fixture = `import std/str as search

_position(i uint) uint: i
_probe(text, needle str, i uint) uint:
 slots uint[2]
 slots[_position(i)]=if off=search.find(text,needle): off else: text.len // Offset in bytes 🪴
 slots[i]
`
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...frame } = read(source, 3)
    assert.ok(!frame.paused && !frame.mixed, frame.text)
    assert.deepEqual(preview(source, 3), frame)
    const ordered = String.raw`slot\d* := &slots\[_position\(i\)\]\s+` +
      String.raw`if (qq_index\d+_*) := strings\.Index\(text, needle\); \1 >= 0`
    assert.match(frame.text, new RegExp(ordered))
    assert.match(frame.text, /\*slot\d* = off[\s\S]*?\*slot\d* = uint\(len\(text\)\)/)
    assert.equal(frame.text.match(/_position\(i\)/g)?.length, 1)
    for (const [token, rendered] of [['search', 'strings'], ['find', 'Index'], ['off', 'off'], ['len', 'len']]) {
      const offset = source.indexOf(token, source.indexOf('slots[_position'))
      assert.ok(sites.some(site => site.start === offset && site.value === rendered), token)
    }
    assert.ok(sites.some(site => site.start === source.indexOf('2]') && site.value === '2'))
    for (const site of sites) {
      const original = site.sourceValue ?? site.value
      assert.equal(source.slice(site.start, site.start + original.length), original)
      assert.equal(frame.text.slice(site.at, site.at + site.value.length), site.value)
      assert.equal(frame.lines[row(frame.text, site.at) - 1], row(source, site.start))
    }
  }
  const prefix = fixture.replace('uint[2]', '[0x2]uint')
  const prefixed = read(prefix, 3)
  assert.ok(!prefixed.mixed && !prefixed.paused, prefixed.text)
  const hex = prefixed.sites.find(site => site.start === prefix.indexOf('0x2'))
  assert.equal(hex?.sourceValue, '0x2')
  assert.equal(hex?.value, '2')
  assert.equal(prefixed.lines[row(prefixed.text, hex.at) - 1], row(prefix, hex.start))
  const split = 'iface Sink:\n put(\n  row uint[0x2],\n )\n'
  const method = read(split, 3)
  assert.ok(!method.paused && !method.mixed, method.text)
  assert.equal(method.sites.some(site => site.start === split.indexOf('0x2')), false)
  const shadow = fixture.replace('_probe(text', 'struct Cfg: base uint\n_probe(use cfg *Cfg,text')
    .replace('if off=', 'if cfg=').replace(': off else:', ': cfg+base else:')
  const length = fixture.replace(' slots uint', ' n=text.len\n slots uint').replace('else: text.len', 'else: n')
  const nested = fixture.replace('else: text.len', 'else: _position(text.len)')
  const shift = fixture.replace(': off else:', ': off>>off else:')
  const other = fixture.replace('std/str as search', 'project/search')
  const named = fixture.replace('i uint) uint: i', 'first,second uint) uint: first')
    .replace('_position(i)]', '_position(second=0,first=1)]')
  const omitted = fixture.replace('i uint) uint: i', 'i uint=1+0) uint: i').replace('_position(i)]', '_position()]')
  const inferred = length.replace('else: n', 'else: _position(n)')
  const byte = fixture.replace(': off else:', ': text[off] else:')
  const narrow = fixture.replace('str, i uint)', 'str, i byte)')
  const member = fixture.replace('_probe(text', 'struct Info: len uint\nstruct Wrap<T>: item T\n_probe(text')
    .replace('str, i uint)', 'str, i uint, w Wrap<Info>)').replace('else: text.len', 'else: w.item.len')
  const state = fixture.replace('_probe(', 'mut low uint=0\n_text() str uses state {low=1;return "abc"}\n_probe(')
    .replace('str, i uint) uint:', 'str, i uint) uint uses state:')
  const bounds = state.replace('_probe(', '_end() uint uses state {low=1;return 3}\n_probe(')
    .replace('find(text,', 'find(text[low.._end()],')
  const base = state.replace('find(text,', 'find(_text()[low..3],')
  const first = state.replace('find(text,needle)', 'find(_text(),text[low..3])')
  const second = state.replace('find(text,needle)', 'find(text[low..3],_text())')
  const slice = fixture.replace('_probe(', '_probe(slots []uint, ').replace(' slots uint[2]\n', '')
  const pair = fixture.replace('_probe(', '_pair(a,b uint) uint: a\n_probe(')
    .replace('slots[_position(i)]', 'slots[_pair(i,i)]')
  for (const source of [slice.replace('_position(i)]', 'i]'), pair]) {
    assert.match(read(source, 3).text, /strings\.Index/)
  }
  const fallback = [shadow, length, nested, shift, other, named, omitted, inferred, byte, narrow, member,
    bounds, base, first, second, slice, pair.replace('_pair(i,i)', '_pair(_position(i),i)')]
  for (const source of fallback) {
    const frame = read(source, 3)
    assert.ok(frame.mixed && !frame.paused, frame.text)
    const assignment = source.split('\n').find(line => line.includes('=if '))
    assert.ok(frame.text.includes('// qq | ' + assignment), frame.text)
    assert.doesNotMatch(frame.text, /strings\.Index/)
  }
}
