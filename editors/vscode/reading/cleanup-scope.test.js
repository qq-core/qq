const assert = require('node:assert/strict')

module.exports = function checkCleanupScope(read, preview, style) {
  const source = `import std/str
get(flag,second bool,s str) uint uses alloc:
 n uint=7
 x,y=if flag:
  use b=str.buf_from(s)
  (b.len,2)
 elif second:
  defer n++
  (n,2)
 else: (n,0)
 x+y+n
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  for (const operand of ['b.len', 'n,2']) {
    const start = source.lastIndexOf(operand)
    const site = sites.find(s => s.symbol && s.start === start)
    assert.ok(site, operand)
    const row = view.text.slice(0, site.at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, start).split('\n').length)
  }
  if (style === 1) {
    assert.match(view.text, /with closing\(str\.buf_from\(s\)\) as b:\n {12}x, y = \(len\(b\), 2\)/)
    assert.match(view.text, /nonlocal n\s+n \+= 1\n {12}x, y = \(n, 2\)/)
  } else if (style === 2) {
    assert.match(view.text, /using b = str\.buf_from\(s\)\s+;\[x, y\] = \[b\.length, 2\]/)
  } else {
    assert.match(view.text, /onBlockExit\(func\(\) \{ b\.close\(\) \}\)\s+x, y = len\(b\), 2/)
  }
  if (style !== 3) {
    const trusted = read(`get(flag bool) uint:
 n uint=7
 x,y=if flag:
  trust:
   defer n++
   (n,2)
 else: (n,0)
 x+y+n
`, style)
    assert.ok(!trusted.paused && !trusted.mixed, trusted.text)
    if (style === 1) assert.match(trusted.text, /with trust\(\):\s+with ExitStack\(\)[\s\S]+\n {16}x, y = \(n, 2\)/)
    else assert.match(trusted.text, /\/\* trust \*\/ \{\s+using [\s\S]+\[x, y\] = \[n, 2\]/)
  }

  // A local binding can hide the function or module needed to acquire it.
  for (const input of [
    'import std/fs as disk\nload(path str) uses io:\n use disk=disk.open(path) !open: return\n',
    'import std/fs: open\nload(path str)!open uses io:\n use open=open(path)?\n',
    `import std/str
make(s str) str.Buf uses alloc: str.buf_from(s)
size(s str) uint uses alloc:
 use make=make(s)
 make.len
`
  ]) {
    const result = read(input, style)
    assert.ok(!result.paused && result.mixed === (style !== 3), result.text)
    if (style !== 3) assert.match(result.text, /qq \| +use /)
  }
  const wildcard = read('import std/str.*\nget(s str) uint uses alloc:\n use b=buf_from(s)\n b.len\n', style)
  assert.ok(!wildcard.paused && !wildcard.mixed, wildcard.text)
}
