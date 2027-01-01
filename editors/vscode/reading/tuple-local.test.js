const assert = require('node:assert/strict')

module.exports = function checkTupleLocals(read, preview, style) {
  checkSelectors(read, preview, style)
  const project = source => {
    const view = read(source, style)
    const { sites, ...basic } = view
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), basic)
    return view
  }
  const unpack = project('take<F>(f F,n uint) uint: f(n)\nmain() uint:\n a=0\n b=0\n take(move |x uint| { a,b=(x,x+1); a+b },0)\n a+b')
  assert.doesNotMatch(unpack.text, /nonlocal/)
  assert.match(unpack.text, [/a, b = \(x, x \+ 1\)/, /const \[a, b\] = \[x, x \+ 1\]/, /a, b := x, x \+ 1/][style - 1])

  const source = `// 🐎
_read(n uint) uint:
 buf=0
 f=move || {
  buf,n=(2,n+1)
  buf+n
 }
 f()+f()+buf+n
`
  const capture = project(source)
  assert.match(capture.text, [
    /buf, local_n = \(2, n \+ 1\)\s+return buf \+ local_n/,
    /const \[buf, local_n\] = \[2, n \+ 1\]\s+return buf \+ local_n/,
    /buf, n := 2, n \+ 1\s+return buf \+ n/
  ][style - 1])
  assert.match(capture.text, /f\(\) \+ f\(\) \+ buf \+ n/)
  for (const [input, output, line] of [
    ['n=(2', ['n = (2', 'n] = [2', 'n := 2'][style - 1], 5],
    ['n+1', 'n + 1', 5],
    ['n\n }', 'n\n', 6]
  ]) {
    const start = source.indexOf(input)
    const site = capture.sites.find(s => s.symbol && s.start === start)
    assert.ok(site && capture.text.startsWith(output, site.at), capture.text)
    assert.equal(capture.lines[capture.text.slice(0, site.at).split('\n').length - 1], line)
  }
  if (style === 3) return
  const collision = project('_pair(n uint) uint:\n local_n=7\n f=move || { n,v=(n+1,local_n); n+v }\n f()+n\n')
  assert.match(collision.text, /local__n, v[\] ]/)
  assert.match(collision.text, /n \+ 1, local_n/)
  assert.match(collision.text, /return local__n \+ v/)
  const mixed = project('_mixed(n uint) uint:\n f=move |x uint| { x,n=(n+1,x+2); x+n }\n f(3)+n\n')
  assert.match(mixed.text, style === 1 ? /x, local_n = \(n \+ 1, x \+ 2\)/ : /let local_n\s+;\[x, local_n\] = \[n \+ 1, x \+ 2\]/)
  assert.doesNotMatch(mixed.text, /nonlocal/)
  const param = project('_param(x uint) uint:\n f=move |x uint| { x,y=(x+1,x+2); x+y }\n f(3)+x\n')
  assert.doesNotMatch(param.text, /nonlocal|local_x|const \[x,/)
  const nested = project('_deep(x uint) uint:\n f=move || {\n  g=move |x uint| { x,v=(x+1,x+2); x+v }\n  g(3)+x\n }\n f()+x\n')
  assert.doesNotMatch(nested.text, /nonlocal x|local_x|const \[x,/)
  for (const body of ['if n>0 { n,v=(n+1,1); return n+v }; n', 'n,v=if n>0: (n+1,2) else: (3,4); n+v']) {
    const branched = read(`_scope(n uint) uint:\n f=move || { ${body} }\n f()+n\n`, style)
    assert.match(branched.text, /qq \| _scope/)
  }
}

function checkSelectors(read, preview, style) {
  for (const eol of ['\n', '\r\n']) {
    const source = `// 🐎
struct Record: _0 uint, _1 uint, _01 uint
_pair(p (uint,str)) uint: p.0
_wide(p (uint,bool,str)) str: p.2
_named(r Record) uint: r.0+r._1+r._01
_explicit(p (uint,str)) str: p._1
_nested(p ((uint,str),bool)) str: (p.0).1
_pointer(p const *(uint,str)) uint: p.0
_literal() uint: (9,"nine").0
_local() uint:
 p=(4,"four")
 p.0
_interpolated(p (uint,str)) Buf: f"🐴{p.0x1}"
_dereferenced(p const *(uint,str)) uint: (*p).0
_radix(p (uint,str)) str: p. 0B_01
_decimal(p (uint,str)) uint: p.0_0
_label(prefix str,name str) str: prefix+name
_escaped(p (uint,str)) Buf: f"{_label(\\"🐴\\",p. 0X_1)}"
_explicit_zero(p (uint,str)) uint: p._0
_chained(p ((uint,str),bool)) str: p.0.0O_1
`.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(source, style), view)
    const suffix = (digit, go) => style === 3 ? `.${go}` : `[${digit}]`
    for (const expression of [
      `p${suffix(0, 'First')}`, `p${suffix(2, 'V3')}`, 'r._0 + r._1 + r._01',
      `p${suffix(1, 'Second')}`, `p${suffix(0, 'First')}${suffix(1, 'Second')}`,
      style === 3 ? 'p.First' : 'deref(p)[0]',
      style === 3 ? '(*p).First' : 'deref(p)[0]',
      ["(9, \"nine\")[0]", '[9, "nine"][0]', 'tuple(9, "nine").First'][style - 1]
    ]) assert.ok(view.text.includes(expression), view.text)
    const rows = source.split(eol)
    for (const [line, authored, go, other] of [
      [3, '0', 'First', '0'], [4, '2', 'V3', '2'], [5, '0', '_0', '_0'],
      [6, '_1', 'Second', '1'], [7, '0', 'First', '0'], [7, '1', 'Second', '1'],
      [8, '0', 'First', '0'], [9, '0', 'First', '0'], [12, '0', 'First', '0'],
      [13, '0x1', 'Second', '1'], [14, '0', 'First', '0'],
      [15, '0B_01', 'Second', '1'], [16, '0_0', 'First', '0'], [18, '0X_1', 'Second', '1'],
      [19, '_0', 'First', '0'], [20, '0', 'First', '0'], [20, '0O_1', 'Second', '1']
    ]) {
      const selector = rows[line - 1].match(new RegExp(`\\.\\s*${authored}\\b`))
      assert.ok(selector, `${line} ${authored}`)
      const start = rows.slice(0, line - 1).join(eol).length + eol.length + selector.index + selector[0].length - authored.length
      const matches = sites.filter(site => site.start === start)
      assert.equal(matches.length, 1, `${line} ${authored} ${view.text}`)
      const [site] = matches
      assert.equal(site.sourceValue, authored)
      assert.equal(site.value, style === 3 ? go : other)
      assert.equal(view.lines[view.text.slice(0, site.at).split('\n').length - 1], line)
    }
    const continued = `_continued(p (uint,str)) uint:\n (\n  p.\n  0x0\n )\n`.replaceAll('\n', eol)
    const keepRows = read(continued, style)
    assert.match(keepRows.text, /qq \|   0x0/)
    const number = keepRows.sites.find(site => site.start === continued.indexOf('  0x0') + 2)
    assert.equal(number.value, '0x0')
    assert.equal(keepRows.lines[keepRows.text.slice(0, number.at).split('\n').length - 1], 4)
  }
  const map = read('import std/map: Map\n_scan(m const *Map<uint,uint>) uint:\n for pair in m: return pair.0 + *pair.1\n 0\n', style)
  assert.ok(!map.paused && !map.mixed, map.text)
  assert.match(map.text, style === 3 ? /pair\.First \+ \*pair\.Second/ : /pair\[0\] \+ deref\(pair\[1\]\)/)
  const target = '_write(p *(uint,str)) uses mem: p.0=7\n'
  const write = read(target, style)
  assert.match(write.text, [/qq \| _write/, /deref\(p\)\[0\] = 7/, /p\.First = 7/][style - 1])
  const link = write.sites.filter(site => site.start === target.indexOf('.0') + 1)
  assert.equal(link.length, 1)
  assert.equal(link[0].value, style === 3 ? 'First' : '0')
  assert.equal(write.lines[write.text.slice(0, link[0].at).split('\n').length - 1], 1)
  const calls = `pair(n uint) (uint,uint): (n,n+1)
lookup(n uint) (uint,uint)!empty:
 if n==0: fail empty
 pair(n)
first(n uint) uint: pair(n).0
last(n uint) uint!empty: (lookup(n)?).1
`
  const { sites, ...result } = read(calls, style)
  assert.ok(!result.paused && !result.mixed, result.text)
  assert.deepEqual(preview(calls, style), result)
  for (const [source, text, field] of [
    ['pair(n).0', 'tuple(pair(n)).First', 'pair(n)[0]'],
    ['(lookup(n)?).1', 'propagate(lookup(n)).Second', 'lookup(n)[1]']
  ]) {
    const site = sites.find(s => s.start === calls.indexOf(source) + source.length - 1)
    const expected = style === 3 ? text : field
    assert.ok(result.text.includes(expected), result.text)
    assert.equal(site?.value, style === 3 ? text.split('.').at(-1) : source.at(-1))
  }
  const unknown = read('_unknown<T>(p T) uint: p.0 + 1\n', style)
  assert.ok(unknown.mixed && !unknown.paused, unknown.text)
  assert.match(unknown.text, /return p\.0 \+ 1/)
  assert.doesNotMatch(unknown.text, /qq \| _unknown/)
  assert.equal(unknown.sites.find(site => site.sourceValue === '0').value, '0')
}
