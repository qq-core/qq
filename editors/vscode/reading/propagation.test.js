const assert = require('node:assert/strict')

function checkFactoryAssignments(read) {
  const reassigned = `import std/fs as disk

struct Item: value uint
struct Maker: value uint

initial() (Item,uint): (Item{value=3},0)
Maker.open() Item: Item{value}

Item.close_checked() uint!broken:
 if value==0: fail broken
 value

run(flag bool) uint!broken:
 item,_=initial()
 if flag:
  disk=Maker{value=0}
  item=disk.open()
 _=item.close_checked()?
 7
`
  const retained = `import std/fs as disk

struct Marker: value uint
Marker.tag() uint: value

inspect(path str) uint!open|write uses io:
  file = disk.open(path)?
  if path.len > 0:
    disk = Marker{value=3}
    n = disk.tag()
    file.close_checked()?
    return n
  file.close_checked()?
  return 0
`
  for (const [source, receiver, count] of [[reassigned, 'item', 1], [retained, 'file', 2]]) {
    const result = read(source, 3)
    assert.ok(!result.paused && !result.mixed, result.text)
    const links = result.sites.filter(s => s.symbol && source.slice(s.start - receiver.length - 1, s.start) === receiver + '.'
      && s.value === 'close_checked')
    assert.equal(links.length, count, result.text)
    for (const link of links) {
      const row = result.text.slice(0, link.at).split('\n').length - 1
      assert.equal(result.lines[row], source.slice(0, link.start).split('\n').length)
    }
  }
  const local = read(reassigned, 3).text
  assert.match(local, /_ = propagate\(item\.close_checked\(\)\)/)
  const imported = read(retained, 3).text
  assert.doesNotMatch(imported, /propagate\(file\.close_checked\(\)\)/)
  assert.equal((imported.match(/if err := file\.close_checked\(\); err != nil/g) ?? []).length, 2, imported)
}

function checkInferredSuccess(read, style) {
  const fixture = `pick(n uint)!empty:
 if n==0: fail empty
 n
ready(flag bool)!empty:
 if !flag: fail empty
 flag
total(n uint) uint!empty:
 v=pick(n)?
 v+1
ignore(n uint):
 _=pick(n)
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const view = read(source, style)
    const { sites, text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(read(source, style), view)
    const row = (s, at) => s.slice(0, at).split('\n').length
    const tokens = [source.indexOf('\n n') + 2, source.lastIndexOf(' flag') + 1, source.indexOf('pick(n)?')]
    if (style !== 2) tokens.push(source.indexOf('n uint') + 2, source.indexOf('flag bool') + 5)
    for (const start of tokens) {
      const matches = sites.filter(s => s.start === start)
      assert.equal(matches.length, 1, text)
      assert.equal(lines[row(text, matches[0].at) - 1], row(source, start))
    }
    if (style === 1) {
      assert.match(text, /def pick\(n: uint\) -> uint:/)
      assert.match(text, /return n(?:\n|$)/)
      assert.match(text, /def ready\(flag: bool\) -> bool:/)
      assert.match(text, /return flag(?:\n|$)/)
    } else if (style === 2) {
      assert.match(text, /function pick\(n: number\): number/)
      assert.match(text, /return n(?:\n|$)/)
      assert.match(text, /function ready\(flag: boolean\): boolean/)
      assert.match(text, /return flag(?:\n|$)/)
    } else {
      assert.match(text, /func pick\(n uint\) \(uint, error\)/)
      assert.match(text, /return 0, errors\.New\("empty"\)/)
      assert.match(text, /return n, nil/)
      assert.match(text, /func ready\(flag bool\) \(bool, error\)/)
      assert.match(text, /return false, errors\.New\("empty"\)/)
      assert.match(text, /return flag, nil/)
      assert.match(text, /v, err := pick\(n\)\s+if err != nil \{\s+return 0, err/)
      assert.match(text, /_, _ = pick\(n\)/)
    }
  }
}

module.exports = function checkPropagation(read, style) {
  checkInferredSuccess(read, style)
  require('./io.test')(read, style)
  const source = `import std/fs as disk
_get(n uint) uint!read:
 if n==0: fail read
 n
_pair(n uint) (uint,uint)!read:
 a=_get(n)?
 (a,n)
_log(n uint)!read: _=_get(n)?
_identity(n uint) uint: n
_forward(n uint) uint!read: _get(n)?
_plain(n uint) uint!read: _identity(n)?
_run(err uint) (uint,uint)!read:
 first=_get(err)?
 _log(first)?
 first=_get(first)?
 a,b=_pair(first)?
 _=_pair(b)?
 plain=_identity(b)?
 typed uint=_get(a)?
 (typed,plain)
_shadow(n uint) uint!read:
 if n>0:
  n uint=_get(n)?
  return n
 0
struct Counts: size uint
_read(file *disk.File) Counts!read uses io:
 buf byte[64]
 n=file.read(buf)?
 Counts{size=n}
_write(path str)!open|write uses io:
 file=disk.create(path)?
 file.write_all("🍋")?
 file.close_checked()?
_optional(input ?uint) ?uint:
 n=input?
 n
test "require the value":
 n=_get(1)?
 assert(n==1)
`
  const view = read(source, style)
  const { text, lines, sites } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.equal(lines.length, text.split('\n').length)
  assert.match(text, /require_value\(_get\(1\)\)/)
  assert.match(text, /propagate\(input\)/)
  for (const call of ['_get(err)', '_log(first)', '_get(first)', '_pair(first)', '_pair(b)', 'read(buf)', 'write_all("🍋")', 'close_checked()']) {
    const start = source.indexOf(call)
    const site = sites.find(s => s.symbol && s.start === start)
    assert.ok(site, call)
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
  if (style !== 3) return
  checkFactoryAssignments(read)
  assert.match(text, /first, err1 := _get\(err\)\s+if err1 != nil \{\s+return 0, 0, err1/)
  assert.match(text, /if err1 := _log\(first\); err1 != nil/)
  const saved = /(result\d+), err1 := _get\(first\)\s+if err1 != nil \{\s+return 0, 0, err1\s+\}\s+first = \1\b/.exec(text)
  assert.ok(saved, text)
  const clash = read(source.replaceAll('plain=', saved[1] + '=').replace('typed,plain', 'typed,' + saved[1]), style)
  assert.ok(clash.text.includes(saved[1] + '_, err1 := _get(first)'), clash.text)
  assert.match(text, /a, b, err1 := _pair\(first\)/)
  assert.match(text, /if _, _, err1 := _pair\(b\); err1 != nil/)
  assert.match(text, /(result\d+), err1 := _get\(a\)[^}]*\}\s+var typed uint = \1/)
  assert.match(text, /if n > 0 \{\s+(result\d+), err1 := _get\(n\)[^}]*\}\s+var n uint = \1/)
  assert.match(text, /return _get\(n\)\s+\}/)
  assert.match(text, /return _identity\(n\), nil/)
  assert.match(text, /plain := _identity\(b\)/)
  assert.match(text, /n, err1 := file\.read\(buf\)\s+if err1 != nil \{\s+return Counts\{\}, err1/)
  assert.match(text, /file, err1 := disk\.create\(path\)/)
  assert.match(text, /if err1 := file\.write_all\("🍋"\); err1 != nil/)
  const inferred = read(`bad(n uint) uint:
 if n==0: fail read
 n
relay(n uint) uint!read:
 value=bad(n)?
 value
`, style)
  assert.match(inferred.text, /value := propagate\(bad\(n\)\)/)
  const untyped = read(`_pair(n uint)!bad:
 if n==0: fail bad
 (n,n+1)
_caller(n uint) uint!bad:
 _=_pair(n)?
 n
`, style)
  assert.match(untyped.text, /_ = propagate\(_pair\(n\)\)/)
  const field = read(`struct R: n uint
_get(n uint) uint!bad: n
R.read() uint!bad:
 n uint=_get(n)?
 n
`, style)
  assert.match(field.text, /_get\(self.n\)[^}]*\}\s+var n uint = result/)
  const global = read(`import std/fs
struct Probe: value uint
Probe.open(path str) uint: value
mut fs=Probe{3}
_run() uint!bad uses state:
 n=fs.open("ok")?
 n
`, style)
  assert.match(global.text, /n := propagate\(fs.open\("ok"\)\)/)
  const sibling = read(source.replace('std/fs', 'local/files'), style)
  assert.match(sibling.text, /n := propagate\(file\.read\(buf\)\)/)
  assert.match(sibling.text, /file := propagate\(disk\.create\(path\)\)/)
  checkTypedRows(read, style)
}


function checkTypedRows(read, style) {
  const multi = `load(n uint) uint!bad:
 if n==0: fail bad
 n+1
twice(n uint) uint!bad:
 first uint=load( // start
  n // input
 )?
 if n>0:
  n uint=load(
   n
  )?
  return first+n
 first
invoke(f Fn() uint uses alloc) uint!bad uses alloc: load(f())?
collect(n uint) uint!bad uses alloc:
 append uint=invoke(
  || { values Vec<uint>=[1,2]; values.push(n); values.len as uint }
 )?
 append
size(xs const []uint) uint!bad:
 len uint=load(
  xs.len as uint
 )?
 len
`
  const result = read(multi, style)
  const { sites } = result
  assert.ok(!result.paused && !result.mixed, result.text)
  assert.deepEqual(read(multi, style), result)
  for (const mark of ['first uint=', 'n uint=', 'append uint=', 'len uint=']) {
    for (const start of [multi.indexOf(mark), multi.indexOf(mark) + mark.indexOf('uint')]) {
      const hits = sites.filter(s => s.start === start)
      assert.equal(hits.length, 1, mark)
      const row = result.text.slice(0, hits[0].at).split('\n').length - 1
      assert.equal(result.lines[row], multi.slice(0, start).split('\n').length, mark)
    }
  }
  assert.match(result.text, /var (\w+) uint\s+\1, err := load\( \/\/ start\s+n, \/\/ input/)
  const shadow = /var (\w+) uint\s+\1, (qq_err\d+_*) := load\(\s+n,\s+\)\s+if \2 != nil/.exec(result.text)
  assert.ok(shadow, result.text)
  assert.ok(result.text.includes('n := ' + shadow[1]))
  assert.match(result.text, /uint\(len\(xs\)\)[\s\S]*\blen := /)
  assert.match(result.text, /values = append\(values, n\)[\s\S]*\bappend := /)
  assert.doesNotMatch(result.text, /var append\b/)
}
