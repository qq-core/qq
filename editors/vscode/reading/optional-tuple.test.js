const assert = require('node:assert/strict')

module.exports = function checkOptionalTuple(read, style) {
  caughtReturn(read, style)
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
  // Catch assignments unpack the call once. Unhandled tags still propagate.
  const early = `pair(x uint) (uint,bool)!empty|other:
 if x==0: fail empty
 if x==1: fail other
 (x+1,x>2)
count(n uint) uint!other:
 left,right=pair(n) !empty {
  return 17
 }
 if right: left*10 else: left
`
  const result = read(early, style)
  assert.ok(!result.mixed && !result.paused, result.text)
  if (style === 2) assert.equal((result.text.match(/\blet\b/g) || []).length, 1, result.text)
  assert.match(result.text, [
    /try:\s+left, right = pair\(n\)\s+except empty:\s+return 17/,
    /let left, right\s+try \{\s+\[left, right\] = pair\(n\)\s+\} catch \(err\)/,
    /left, right, err := pair\(n\)\s+if err != nil && \(err\.Error\(\) == "empty"\) \{\s+return 17, nil\s+\}\s+if err != nil \{\s+return 0, err/
  ][style - 1])
  for (const word of ['left,right', 'right=pair', 'pair(n)', 'n) !empty', '17']) {
    const start = early.indexOf(word)
    const site = result.sites.find(s => s.start === start)
    assert.ok(site, word)
    assert.equal(result.lines[result.text.slice(0, site.at).split('\n').length - 1], early.slice(0, start).split('\n').length)
  }
  const previous = `update(a,b uint,next ?(uint,uint)) uint:
 a,b=next else {
  if a==0: return b
  return a
 }
 a+b
`
  const changed = read(previous, style)
  assert.ok(!changed.paused && !changed.mixed, changed.text)
  assert.match(changed.text, /if \(?result\d+ (?:is not None|!== null|!= nil)[^\n]*\s+;?\[?a, b\]? = result\d+/)
  for (const word of ['a,b=next', 'b=next', 'next else', 'a==0', 'b\n  return']) {
    const site = changed.sites.find(s => s.start === previous.indexOf(word))
    assert.ok(site, word)
    assert.equal(changed.lines[changed.text.slice(0, site.at).split('\n').length - 1], previous.slice(0, site.start).split('\n').length)
  }
  const arms = `fetch(n uint) !busy|gone:
 if n==0: fail busy
 fail gone
check(n uint) str:
 fetch(n) catch {
  busy as reason {
   return reason
  }
  _ as reason {
   return reason
  }
 }
 "ok"
`
  const caughtArm = read(arms, style)
  assert.ok(!caughtArm.paused && !caughtArm.mixed, caughtArm.text)
  for (const { index } of arms.matchAll(/reason/g)) {
    const site = caughtArm.sites.find(s => s.start === index)
    assert.ok(site, caughtArm.text)
    assert.equal(caughtArm.lines[caughtArm.text.slice(0, site.at).split('\n').length - 1], arms.slice(0, index).split('\n').length, caughtArm.text)
  }
  if (style === 3) {
    const generic = read('pick<T>(n T) ?(T,bool): (n,true)\n' + source.slice(source.indexOf('count(')), style)
    assert.match(generic.text, /qq \| .*n,b=if flag/)

    const overwrite = early.replace(' left,right=', ' left=9\n left,right=').replace('return 17', 'return left')
    assert.match(read(overwrite, style).text, /qq \| .*left,right=pair\(n\) !empty \{/)
    const payload = `pair() (uint,bool)!bad(uint): fail bad(7)
count() uint:
 errorPayload,ok=pair() !bad(code): return code
 if ok: errorPayload else: 0
`
    assert.match(read(payload, style).text, /code := qq\.errorPayload\(err\)/)
  }
}

function caughtReturn(read, style) {
  const fixture = `read_pair(n uint, calls *uint) (uint,bool)!bad(uint)|late:
 *calls+=1
 if n==0: fail bad(7)
 if n==1: fail late
 (n,n>2)
recover(result1,err,n uint,calls *uint) (uint,bool)!late:
 return read_pair(
  n,
  calls
 ) catch {
  bad(extra): (result1+extra+err,false)
 }?
tail(n uint,calls *uint) (uint,bool):
 read_pair(n,calls) catch {
  bad(extra): (extra,false)
  // Use the backup for the other error 🍃
  _: (n,true)
 }
single(n uint) (uint,uint)!bad:
 if n==0: fail bad
 (n,n+1)
inline(n uint) (uint,uint):
 return single(n) !bad: (11,12)
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { text, lines, sites, mixed, paused } = read(source, style)
    assert.ok(!mixed && !paused, text)
    for (const token of ['read_pair(' + eol, 'calls' + eol + ' )', 'bad(extra): (result1',
      'extra): (result1', 'result1+extra', 'false)', '11,12']) {
      const start = source.indexOf(token)
      assert.ok(start >= 0 && sites.some(s => s.start === start &&
        lines[row(text, s.at) - 1] === row(source, start)), token + '\n' + text)
    }
    const backup = text.indexOf('Use the backup')
    assert.ok(backup >= 0, text)
    assert.equal(lines[row(text, backup) - 1], row(source, source.indexOf('Use the backup')))
    if (style !== 3) continue
    assert.match(text, /result1_, result2, err1 := read_pair\(\s+n,\s+calls,\s+\)/)
    assert.match(text, /return result1 \+ extra \+ err, false, nil\s+\}\s+if err1 != nil \{\s+return 0, false, err1\s+\}\s+return result1_, result2, nil/)
    assert.match(text, /if err1 != nil \{\s+return n, true\s+\}\s+return result1_, result2/)
    assert.match(text, /result1_, result2, err1 := single\(n\)[\s\S]+return 11, 12\s+\}\s+return result1_, result2/)
    assert.ok(!sites.some(site => site.value === 'result1_' || site.value === 'result2'))
  }
  if (style !== 3) return
  const computed = read(fixture.replace('!bad: (11,12)', '!bad: backup(n)') +
    'backup(n uint) (uint,uint): (0,n)\n', style)
  assert.ok(computed.mixed && !computed.paused, computed.text)
  assert.match(computed.text, /qq \| .*return single\(n\) !bad: backup\(n\)/)
  const unresolved = read('import external\n' + fixture.replace('return single(n)', 'return external.single(n)'), style)
  assert.ok(unresolved.mixed && !unresolved.paused, unresolved.text)
  assert.match(unresolved.text, /qq \| .*return external\.single\(n\) !bad/)
  const alias = `type Read = bad | late
read_pair(n uint) (uint,bool)!Read:
 if n==0: fail bad
 if n==1: fail late
 (n,true)
recover(n uint) (uint,bool):
 read_pair(n) !bad: (6,false) !late: (7,false)
`
  const unknownCoverage = read(alias, style)
  assert.ok(unknownCoverage.mixed && !unknownCoverage.paused, unknownCoverage.text)
  assert.match(unknownCoverage.text, /qq \| .*read_pair\(n\) !bad: \(6,false\) !late: \(7,false\)/)
  const aliasArm = read(alias.replace('!bad: (6,false) !late: (7,false)', '!Read: (6,false)'), style)
  assert.ok(aliasArm.mixed && !aliasArm.paused, aliasArm.text)
  assert.match(aliasArm.text, /qq \| .*read_pair\(n\) !Read: \(6,false\)/)
  const wildcard = read(alias.replace('!bad: (6,false) !late: (7,false)', 'catch { bad: (6,false), _: (7,false) }'), style)
  assert.ok(!wildcard.mixed && !wildcard.paused, wildcard.text)
  assert.match(wildcard.text, /if err != nil \{\s+return 7, false\s+\}\s+return result1, result2/)
}
