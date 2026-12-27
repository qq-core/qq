const assert = require('node:assert/strict')

module.exports = function checkOptionals(read, style) {
  require('./optional-tuple.test')(read, style)
  const source = `pick(x ?uint) ?uint: x
fallback() uint: 7
choose(previous uint, value ?uint) uint:
 previous=pick(value) else return previous
 previous
reuse(previous uint, value ?uint) uint:
 previous=value else { previous+1 }
 previous
once(value ?uint) uint:
 x=pick(value) ?? fallback()
 x
nested(a,b ?uint, flag bool) uint:
 if flag: a ?? (b ?? 4) else: 6
last(value ?bool) bool: value ?? true
update(i *uint,x ?uint) ?uint { *i=1; x }
saved(input ?uint) uint:
 data=[2,3]
 i=0
 data[i]=update(&i,input) else { i+=1; data[0]+i }
 data[0]
checked(ok bool) ?uint!bad:
 if !ok: fail bad
 none
recover(ok bool) uint:
 x=(checked(ok) !bad: return 9) ?? fallback()
 x
`
  const view = read(source, style)
  const { text, lines, sites } = view
  const guarded = /(qq_value\d+) :?= pick\(value\)\s+if \(?\1 (?:is None:|=== null\) \{|== nil \{)\s+return previous\s+\}?\s*previous = (\*?)\1\b/.exec(text)
  assert.ok(guarded && !view.mixed && !view.paused, text)
  assert.equal(guarded[2], style === 3 ? '*' : '')
  const clash = read(source.replaceAll('previous', guarded[1]), style)
  assert.ok(clash.text.includes(guarded[1] + ' = ' + guarded[2] + guarded[1] + '_'), clash.text)
  assert.match(text, [
    /previous = value if value is not None else previous \+ 1/,
    /previous = value \?\? previous \+ 1/,
    /if (qq_value\d+) == nil \{\s+previous = previous \+ 1\s+\} else \{\s+previous = \*\1/
  ][style - 1])
  assert.match(text, [
    /x = pick\(value\)\s+if x is None:\s+x = fallback\(\)/,
    /const x = pick\(value\) \?\? fallback\(\)/,
    /var x uint\s+if (qq_value\d+) := pick\(value\); \1 != nil \{\s+x = \*\1\s+\} else \{\s+x = fallback\(\)/
  ][style - 1])
  if (style === 1) {
    assert.match(text, /return \(a if a is not None else b if b is not None else 4\) if flag else 6/)
    assert.match(text, /return value if value is not None else True/)
  }
  if (style === 3) {
    assert.match(text, /orElse\(a, func\(\) uint \{ return orElse\(b, func\(\) uint \{ return 4/)
    assert.match(text, /orElse\(value, func\(\) bool \{ return true/)
    assert.match(text, /var x uint\s+if (qq_value\d+) := result\d+; \1 != nil/)
    const scoped = read(`get(n uint) uint: n+1
pick(n uint) ?uint: n
step(x uint) uint:
 get=pick(get(x)) ?? 9
 get
small(n byte) byte: n
widen(v ?uint,n byte) uint: v ?? small(n)
`, style)
    assert.ok(!scoped.mixed && !scoped.paused, scoped.text)
    assert.match(scoped.text, /get := orElse\(pick\(get\(x\)\), func\(\) uint \{ return 9/)
    assert.match(scoped.text, /func\(\) uint \{ return uint\(small\(n\)\)/)
    const lookup = read('at(xs []byte) byte:\n x=xs?[1] ?? 42\n x\n', style)
    assert.match(lookup.text, /var x byte\s+if (qq_value\d+) := get_optional\(xs, 1\); \1 != nil \{\s+x = \*\1/)
  }
  assert.match(text, /(qq_slot\d+) :?= (?:ref\(|&)data\[i\]\)?\s+(?:const )?(qq_value\d+) :?= update\([\s\S]*?\*?\1(?:\[0\])? = data\[0\] \+ i[\s\S]*?\*?\1(?:\[0\])? = \2/)
  assert.match(text, /checked\(ok\)[\s\S]*?bad[\s\S]*?return 9[\s\S]*?fallback\(\)/)
  assert.equal((text.match(/checked\(ok\)/g) || []).length, 1)
  assert.equal(lines.length, text.split('\n').length)
  assert.ok(!sites.some(s => /^qq_(?:value|slot)\d/.test(s.value)))
  for (const token of ['pick(value)', 'data[i]', 'update(&i', 'checked(ok)', 'fallback()\n x']) {
    const site = sites.find(s => s.symbol && s.start === source.indexOf(token))
    assert.ok(site, token)
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], source.slice(0, site.start).split('\n').length)
  }

  // The success path unwraps exactly one layer, even for a present zero.
  const exits = `get(n ?uint) uint: n ?? { return 7 }
take(n ?uint) uint: return n else return 5
nested(n ? ?uint) ?uint: n ?? { return none }
promote(n ?uint) ?uint: n ?? { return none }
pair(p ?(uint,uint)) (uint,uint): p else return (5,6)
stop(n ?uint) uint!bad: n ?? { fail bad }
`
  const ret = read(exits, style)
  assert.ok(!ret.paused && !ret.mixed, ret.text)
  if (style === 3) {
    assert.equal((ret.text.match(/return \*result\d+/g) || []).length, 4, ret.text)
    assert.match(ret.text, /return (result\d+)\.First, \1\.Second/)
    assert.match(ret.text, /return \*result\d+, nil/)
    assert.match(ret.text, /func promote\([^{}]+\{[^{}]+\{[^{}]+\}\s+return result\d+\s*\}/)
  }
  for (const { index } of exits.matchAll(/(?:n|p) (?:\?\?|else)/g)) {
    const sites = ret.sites.filter(s => s.start === index)
    assert.equal(sites.length, 1, ret.text)
    const row = ret.text.slice(0, sites[0].at).split('\n').length - 1
    assert.equal(ret.lines[row], exits.slice(0, index).split('\n').length)
  }
}
