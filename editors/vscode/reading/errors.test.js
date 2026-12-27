const assert = require('node:assert/strict')

module.exports = function checkErrorPayloads(read, preview, style) {
  caughtReassignment(read, preview, style)
  if (style === 3) {
    unusedGoPayloads(read, preview)
    goTryWidening(read, preview)
    goTryReassignment(read, preview)
  }
  const source = `type Read=eof|bad(uint)
type Flag=bad(bool)
mut hits=0
touch(n uint) uint uses state { hits+=1; n }
direct(n uint) uint!bad(uint) uses state: fail bad(touch(n))
guard(n uint) uint!Read uses state:
 n>0 else fail bad(touch(13))
 n
unwrap(x ?uint) uint!Read uses state: return x else fail bad(touch(21))
tail(x ?uint) uint!Read: x else fail bad(31)
read(n uint) uint!Read:
 if n==0: fail eof
 fail bad(n)
payload(n uint) uint:
 v=read(n) !eof: 0 !bad(code): code+1
 v
tag(n uint) uint:
 v=read(n) !eof: 0 !bad as label: label.len
 v
pair() (uint,uint)!bad(uint): fail bad(8)
exit() uint:
 a,b=pair() !bad(reason): return reason
 a+b
`
  const { sites, ...view } = read(source, style)
  const { text, lines } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.deepEqual(preview(source, style), view)
  assert.equal(lines.length, text.split('\n').length)
  const typed = style === 2 ? 'bad<number>' : 'bad[uint]'
  assert.ok(text.includes('eof | ' + typed), text)
  assert.ok(text.includes(style === 2 ? 'bad<boolean>' : 'bad[bool]'), text)
  assert.ok(text.includes(['raises ', 'throws ', 'errors '][style - 1] + typed), text)
  const tag = sites.find(s => s.start === source.indexOf('bad(touch(n))'))
  assert.ok(tag && tag.symbol && tag.value === 'bad')
  assert.equal((text.match(/touch\(/g) || []).length, 4)
  for (const value of ['touch(n)', 'touch(13)', 'touch(21)', '31']) {
    const failure = ['raise bad(' + value + ')', 'throw { tag: "bad", payload: ' + value + ' }',
      'return 0, errorWithPayload("bad", ' + value + ')'][style - 1]
    assert.ok(text.includes(failure), text)
    const site = sites.find(s => s.start === source.indexOf(value))
    assert.ok(site, value)
    assert.equal(site.at, text.indexOf(failure) + failure.indexOf(value))
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], source.slice(0, site.start).split('\n').length)
  }
  assert.match(text, [
    /except bad as code:\s+code = code\.args\[0\]\s+v = code \+ 1/,
    /let code = err\.payload\s+v = code \+ 1/,
    /code := errorPayload\(err\)\s+v = code \+ 1/
  ][style - 1])
  assert.match(text, [/label = label\.__class__\.__name__/, /let label = err\.tag/, /label := err\.Error\(\)/][style - 1])
  assert.match(text, [/reason = reason\.args\[0\]/, /let reason = err\.payload/, /a, b, err := pair\(\)[\s\S]+reason := errorPayload\(err\)/][style - 1])
  if (style === 3) assert.equal((text.match(/return \*result\d+, nil/g) || []).length, 2)
  // Keep the original expression when lowering it would drop a binder or force the failure argument.
  for (const line of [
    'expr(n uint) uint uses state: 1+(direct(n) !bad(code): code)',
    'nested(x ?uint) uint!Read uses state: touch(x else fail bad(touch(53)))'
  ]) {
    const raw = read(source + line + '\n', style)
    assert.ok(raw.mixed && !raw.paused && raw.text.includes(line), raw.text)
  }
}

function unusedGoPayloads(read, preview) {
  const fixture = `port(n uint) uint!missing(uint)|ranged(uint):
 if n==0: fail missing(n)
 if n>65535: fail ranged(n)
 n
fallback(n uint) uint:
 port(n) catch {
  missing(rejected)|ranged(rejected): 443 // Keep the source comment 🍃
 }
report(n uint) uint:
 port(n) !missing(received): received !ranged: 443
pair(n uint) (uint,uint)!missing(uint)|late:
 if n==0: fail missing(n)
 if n==1: fail late
 (n,n+1)
tuple_fallback(n uint) (uint,uint):
 pair(n) catch {
  missing(skipped): (443,80)
  late: (80,443)
 }
unpack(n uint) uint:
 a,b=pair(n) catch {
  missing(packet): return 443
  late: (80,443)
 }
 a+b
type PortError=missing(uint)
from_alias(n uint) uint!PortError: fail missing(n)
keep_unknown(n uint) uint:
 from_alias(n) !missing(indirect): 443
`
  const row = (s, at) => s.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, 3)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, 3), view)
    for (const [tag, name, fallback] of [
      ['ranged', 'rejected', 'return 443'],
      ['missing', 'skipped', 'return 443, 80'],
      ['missing', 'packet', 'return 443']
    ]) {
      const start = source.indexOf(tag + '(' + name + ')') + tag.length + 1
      const at = text.indexOf(name + ' := errorPayload(err); _ = ' + name)
      assert.ok(at >= 0, text)
      assert.deepEqual(sites.filter(s => s.start === start || s.value === name), [{ at, start, value: name, symbol: true }])
      const index = row(text, at) - 1
      assert.equal(lines[index], row(source, start))
      assert.ok(text.split('\n')[index + 1].trimStart().startsWith(fallback), text)
    }
    const comment = 'Keep the source comment 🍃'
    assert.equal(lines[row(text, text.indexOf(comment)) - 1], row(source, source.indexOf(comment)))
    assert.deepEqual(text.match(/; _ = \w+/g), ['; _ = rejected', '; _ = skipped', '; _ = packet'])
  }
}

function caughtReassignment(read, preview, style) {
  const fixture = `read(n uint) uint!bad(uint)|late:
 if n==0: fail bad(3)
 if n==1: fail late
 n
recover(result,err,n uint) uint:
 result=read(
  n
 ) catch {
  bad(extra): {
   result+=err
   result+extra
  }
  // The other arm can still read result 🍃
  late: read(n) !late: result+err !bad: result+1
 }
 result
early(value,n uint) uint!late:
 value=read(n) !bad(extra): return value+extra
 value
inline(value,n uint) uint!late:
 value=read(n) !bad(extra): { read(n) !bad(again): value+extra+again }
 value
fresh(n uint) uint!late:
 value=read(n) !bad(extra): extra
 value
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, style), view)
    const comment = text.indexOf('other arm')
    assert.ok(comment >= 0, text)
    assert.equal(lines[row(text, comment) - 1], row(source, source.indexOf('other arm')))
    for (const token of ['extra): {', 'result+=err', 'result+extra', 'late: read(n)']) {
      const start = source.indexOf(token)
      assert.ok(sites.some(s => s.start === start && s.symbol &&
        lines[row(text, s.at) - 1] === row(source, start)), token + '\n' + text)
    }
    if (style !== 3) continue
    assert.match(text, /if result1, err1 := read\(\s+n,\s+\); err1 == nil \{\s+result = result1\s+\} else if err1\.Error\(\) == "bad"/)
    const start = source.indexOf('result=read')
    const at = text.indexOf('if result1,') + 'if '.length
    assert.deepEqual(sites.filter(s => s.start === start), [{ at, start, value: 'result1', symbol: false, sourceValue: 'result' }])
    assert.equal(lines[row(text, at) - 1], row(source, start))
    const inline = source.indexOf('value=read(n) !bad(extra): {')
    const inlineLinks = sites.filter(s => s.start === inline && s.sourceValue === 'value')
    assert.equal(inlineLinks.length, 1, text)
    assert.equal(lines[row(text, inlineLinks[0].at) - 1], row(source, inline))
    assert.match(text, /return value \+ extra, nil\s+\} else \{\s+return 0, err1/)
    assert.match(text, /value, err1 := read\(n\)\s+if err1 != nil/)
  }
}

function goTryWidening(read, preview) {
  const fixture = `narrow(n byte) byte!zero:
 if n==0: fail zero
 n
same(n byte) byte!zero: narrow(n)?
forward(n byte) uint!zero: narrow(n)?
explicit(n byte) uint!zero:
 return narrow(n)?
bound(n byte) uint!zero:
 result uint=narrow(n)?
 result
continued(n byte) uint!zero:
 result uint=narrow(
  n
 )?
 result
shadowed(n byte) uint!zero:
 result uint=17
 if n>1:
  result uint=narrow(
   n
  )?
  return result
 result
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, 3)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, 3), view)
    assert.deepEqual(read(source, 3), { ...view, sites })
    assert.match(text, /func same\(n byte\) \(byte, error\) \{\s+\/\/ errors zero\s+return narrow\(n\)/)
    assert.equal((text.match(/if err != nil \{\s+return 0, err/g) || []).length, 5)
    assert.equal((text.match(/return uint\(result\d+\), nil/g) || []).length, 2)
    assert.match(text, /var result uint = uint\(result\d+\)/)
    assert.equal((text.match(/qq_value\d+ = uint\(result\d+\)/g) || []).length, 2)
    for (const cast of text.matchAll(/uint\(result\d+\)/g)) {
      assert.ok(sites.every(s => s.at < cast.index || s.at >= cast.index + cast[0].length), text)
    }
    for (const name of ['forward', 'explicit', 'bound', 'continued', 'shadowed']) {
      const fn = source.indexOf(name + '(')
      const call = source.indexOf('narrow(', fn)
      const argument = source.indexOf('n', call + 'narrow('.length)
      for (const [start, value] of [[call, 'narrow'], [argument, 'n']]) {
        const links = sites.filter(s => s.start === start)
        assert.equal(links.length, 1, name + '\n' + text)
        assert.equal(links[0].value, value)
        assert.equal(lines[row(text, links[0].at) - 1], row(source, start))
      }
      if (name === 'bound' || name === 'continued' || name === 'shadowed') {
        const start = source.lastIndexOf('uint=', call)
        const links = sites.filter(s => s.start === start)
        assert.equal(links.length, 1, name + '\n' + text)
        assert.equal(links[0].value, 'uint')
        assert.equal(lines[row(text, links[0].at) - 1], row(source, start))
      }
    }
  }
}

function goTryReassignment(read, preview) {
  const fixture = `mut hits=0
narrow(n byte) byte!zero uses state:
 hits+=1
 if n==0: fail zero
 n
plain(n byte) byte: n
_seed<uint>(n uint) uint: n
_try_seed<uint>(n uint) uint!zero: n
wide(n byte) uint!zero uses state:
 result uint=17
 result=narrow(n)?
 result
shadowed(n byte) uint!zero uses state:
 result uint=17
 if n>1:
  result byte=29
  result=narrow(n)?
  return result as uint
 result=narrow(n)?
 result
continued(n byte) uint!zero uses state:
 result uint
 result=narrow(
  n
 )?
 result
trusted(n byte) uint!zero uses state:
 result uint=17
 result=trust { narrow(n)? }
 result
inferred(n byte) byte!zero uses state:
 result=_seed<byte>(1)
 result=narrow(n)?
 result
inferred_trust(n byte) byte!zero uses state:
 result=trust { _try_seed<byte>(1)? }
 result=narrow(n)?
 result
infallible(n byte) byte!zero:
 result byte=17
 result=plain(n)?
 result
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, 3)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, 3), view)
    assert.deepEqual(read(source, 3), { ...view, sites })
    const expected = { wide: [true], shadowed: [false, true], continued: [true],
      trusted: [true], inferred: [false], inferred_trust: [false], infallible: [] }
    for (const [name, widths] of Object.entries(expected)) {
      const from = text.indexOf('func ' + name + '(')
      assert.ok(from >= 0, name)
      const end = text.indexOf('\nfunc ', from)
      const fn = text.slice(from, end < 0 ? text.length : end)
      const assignments = [...fn.matchAll(/result = (uint\()?result\d+\)?/g)]
      assert.deepEqual(assignments.map(match => !!match[1]), widths, fn)
    }
    assert.match(text, /result = plain\(n\)/)
    assert.match(text, /\/\* trust \*\/ result\d+, err := narrow\(n\)/)
    for (const match of text.matchAll(/uint\(result\d+\)/g)) {
      assert.ok(sites.every(site => site.at < match.index || site.at >= match.index + match[0].length), text)
    }
    for (const match of source.matchAll(/result=(?:trust \{ )?narrow\(/g)) {
      const start = match.index + match[0].indexOf('narrow')
      const arg = source.indexOf('n', start + 'narrow('.length)
      const positions = [[start, 'narrow'], [arg, 'n']]
      if (row(source, start) === row(source, arg)) positions.push([match.index, 'result'])
      for (const [at, value] of positions) {
        const links = sites.filter(site => site.start === at)
        assert.equal(links.length, 1, [at, value, text].join('\n'))
        assert.equal(links[0].value, value)
        assert.equal(lines[row(text, links[0].at) - 1], row(source, at))
      }
    }
  }
}
