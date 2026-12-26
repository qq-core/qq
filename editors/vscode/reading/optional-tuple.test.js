const assert = require('node:assert/strict')

module.exports = function checkOptionalTuple(read, style) {
  const source = `pick(n uint) ?(uint,bool):
 if n==0: return none
 (n,true)
count(flag bool) uint:
 total=0
 for i..3:
  n,b=if flag {pick(i) else {continue}} else: (7,false)
  if b: total+=n
 total
`
  const view = read(source, style)
  const { text, sites, lines } = view
  assert.ok(!view.mixed && !view.paused, text)
  const guarded = [
    /if flag:\s+(result\d+) = pick\(i\)\s+if \1 is None:\s+continue\s+n, b = \1\s+else:\s+n, b = \(7, False\)/,
    /let n, b\s+if \(flag\) \{\s+const (result\d+) = pick\(i\)\s+if \(\1 === null\) \{\s+continue\s+\}\s+;?\[n, b\] = \1\s+\} else \{\s+\[n, b\] = \[7, false\]/,
    /var n uint\s+var b bool\s+if flag \{\s+(result\d+) := pick\(i\)\s+if \1 == nil \{\s+continue\s+\}\s+n, b = \1\.First, \1\.Second\s+\} else \{\s+n, b = 7, false/
  ][style - 1].exec(text)
  assert.ok(guarded, text)
  assert.equal(text.split('pick(i)').length, 2)
  assert.ok(!sites.some(s => s.value === guarded[1]))
  for (const token of ['n,b=', 'b=if', 'flag {', 'pick(i)', 'i) else', '7,false']) {
    const site = sites.find(s => s.start === source.indexOf(token))
    assert.ok(site, token)
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], 7)
  }
  const clash = read(source.replaceAll('total', guarded[1]), style)
  assert.ok(clash.text.includes(guarded[1] + '_'), clash.text)

  const mixed = read(source.replace(' total=0', ' total=0\n n=0').replace(
    'if flag {pick(i) else {continue}}', 'if i==2: (9,true) elif flag {pick(i) ?? break}'
  ), style)
  assert.ok(!mixed.mixed && !mixed.paused, mixed.text)
  assert.match(mixed.text, /(?:elif |else if \(?)flag[\s\S]+pick\(i\)[\s\S]+break[\s\S]+n, b\]? = result/)
  assert.doesNotMatch(mixed.text, /var n |let n, b|n, b :=/)

  // The call must still resolve to the function before its name becomes a tuple target.
  const shadow = read(source.replace('n,b=', 'pick,b=').replace('total+=n', 'total+=pick'), style)
  assert.match(shadow.text, /qq \| .*pick,b=if flag/)
  const field = read(source.replace('count(', 'struct Foo: n uint\nFoo.count(').replace('pick(i)', 'pick(i+n)'), style)
  assert.match(field.text, /qq \| .*pick\(i\+n\)/)
  const bound = read(source.replace('if flag {', 'if flag: (0,false) elif other=pick(i) {'), style)
  assert.match(bound.text, /qq \| .*elif other=pick\(i\)/)
  if (style === 3) {
    const generic = read('pick<T>(n T) ?(T,bool): (n,true)\n' + source.slice(source.indexOf('count(')), style)
    assert.match(generic.text, /qq \| .*n,b=if flag/)

    // A caught call has multiple Go results. A successful optional has one tuple.
    const tagged = `pair(x uint) (uint,bool)!empty|other:
 if x==0: fail empty
 if x==1: fail other
 (x+1,x>2)
count(n uint) uint!other:
 left,right=pair(n) !empty: return 17
 if right: left*10 else: left
`
    const caught = read(tagged, style)
    assert.match(caught.text, /left, right, err := pair\(n\)\s+if err != nil && \(err\.Error\(\) == "empty"\) \{\s+return 17, nil\s+\}\s+if err != nil \{\s+return 0, err/)
    for (const token of ['left,right', 'right=pair', 'pair(n)', 'n) !empty']) {
      const site = caught.sites.find(s => s.start === tagged.indexOf(token))
      assert.ok(site, token)
      assert.equal(caught.lines[caught.text.slice(0, site.at).split('\n').length - 1], 6)
    }
    const overwrite = tagged.replace(' left,right=', ' left=9\n left,right=').replace('return 17', 'return left')
    assert.match(read(overwrite, style).text, /qq \| .*left,right=pair\(n\) !empty: return left/)
    const payload = `pair() (uint,bool)!bad(uint): fail bad(7)
count() uint:
 errorPayload,ok=pair() !bad(code): return code
 if ok: errorPayload else: 0
`
    assert.match(read(payload, style).text, /code := qq\.errorPayload\(err\)/)
  }
}
