const assert = require('node:assert/strict')

module.exports = function checkErrorPayloads(read, preview, style) {
  caughtReassignment(read, preview, style)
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
