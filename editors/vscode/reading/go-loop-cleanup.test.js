const assert = require('node:assert/strict')

const local = `struct Handle: stamp uint
Handle.close() uses io: print_u(stamp)
main() uses io:
 for i..2: // Each iteration has its own cleanup
  // The resource stays live through this body 🌲
  use tag=Handle{i+20}
  defer print_u(i+30)
  print_u(tag.stamp-10) // Before closing
 print_u(99)
`

const exits = `import std/str
struct Handle: stamp uint
Handle.close() uses io: print_u(stamp)
optional(i uint) ?uint: if i==1: none else: i
checked(i uint) uint!odd:
 if i==1: fail odd
 i
nullable_return() uint uses io:
 for i..3:
  defer print_u(i+20)
  n=optional(i) ??return 90
  print_u(n)
 return 99
nullable_break() uses io:
 for i..3:
  defer print_u(i+20)
  n=optional(i) ??break
  print_u(n)
nullable_continue() uses io:
 for i..3:
  defer print_u(i+20)
  n=optional(i) ??continue
  print_u(n)
question()!odd uses io:
 for i..3:
  defer print_u(i+20)
  print_u(i+checked(i)?)
caught()!odd uses io:
 for i..3:
  defer print_u(i+20)
  n=checked(i) !odd: fail odd
  print_u(n)
branching() uses io:
 for i..3:
  defer print_u(i+20)
  if i==1: return
nested() uses io:
 for i..3:
  defer print_u(i+20)
  if i==0:
   defer print_u(i+30)
   print_u(i)
implicit() uses io:
 for i..3:
  defer print_u(i+20)
  tag=Handle{i+30}
  print_u(tag.stamp)
buffer() str.Buf: str.buf_new()
unknown() uses alloc:
 for _..1:
  use b=buffer()
  _=b.len
`

module.exports = function checkGoLoopCleanup(read, preview) {
  const buffers = `import std/str as words
_f() uses io alloc:
 for _..2:
  use a=words.to_lower("A")
  use b=words.replace_all("x","x","y")
  print_u(a.len+b.len)
`
  const direct = read(buffers, 3)
  assert.ok(!direct.paused && !direct.mixed, direct.text)
  assert.doesNotMatch(direct.text, /onBlockExit/)
  assert.match(direct.text, /(qq_cleanup\w*) := a\.close[\s\S]+(qq_cleanup\w*) := b\.close[\s\S]+\2\(\)\s+\1\(\)/)
  for (const source of [
    buffers.replace('import std/str as words', 'import std/str.*').replaceAll('words.', ''),
    buffers.replace('import std/str as words', '').replaceAll('words.', 'str.'),
    buffers.replace('use a=', 'use words=').replace('a.len', 'words.len'),
    buffers.replace('use b=words.replace_all("x","x","y")', 'use b=a.clone()')
  ]) {
    const fallback = read(source, 3)
    assert.ok(!fallback.paused, fallback.text)
    assert.match(fallback.text, /onBlockExit\(/)
  }
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = local.replaceAll('\n', eol)
    const result = read(source, 3)
    const { sites, ...view } = result
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, 3), view)
    assert.deepEqual(read(source, 3), result)
    assert.match(text, /for i := range uint\(2\) \{ \/\/ Each iteration has its own cleanup\n\t\t\/\/ The resource/)
    const close = /(qq_cleanup\w*) := tag\.close/.exec(text)
    const after = /(qq_cleanup\w*) := func\(\) \{\s+print_u\(i \+ 30\)/.exec(text)
    assert.ok(close && after, text)
    const body = text.indexOf('print_u(tag.stamp - 10) // Before closing')
    const exit = text.indexOf(`\n\t\t${after[1]}()\n\t\t${close[1]}()\n\t}\n\tprint_u(99)`)
    assert.ok(body >= 0 && exit > body, text)
    assert.doesNotMatch(text, /onBlockExit|\bdefer\b/)
    for (const [anchor, spelling, skip] of [['use tag', 'tag', 4], ['defer print_u', 'print_u', 6],
      ['tag.stamp-10', 'tag', 0], ['print_u(99)', 'print_u', 0]]) {
      const start = source.indexOf(anchor) + skip
      const matches = sites.filter(site => site.start === start)
      assert.equal(matches.length, 1, anchor)
      assert.equal(matches[0].sourceValue ?? matches[0].value, spelling)
      assert.equal(lines[row(text, matches[0].at) - 1], row(source, start), anchor)
    }
    for (const [at, length, anchor] of [[close.index, close[1].length, 'use tag'],
      [after.index, after[1].length, 'defer print_u'], [exit + 3, after[1].length, 'tag.stamp-10'],
      [exit + after[1].length + 8, close[1].length, 'tag.stamp-10']]) {
      assert.equal(lines[row(text, at) - 1], row(source, source.indexOf(anchor)))
      assert.ok(!sites.some(site => site.at >= at && site.at < at + length))
    }

    const shadow = local.replace('main()', `main(${close[1]} uint)`).replaceAll('\n', eol)
    const escaped = read(shadow, 3)
    assert.ok(!escaped.paused && !escaped.mixed, escaped.text)
    assert.ok(escaped.text.includes(`${close[1]}_ := tag.close`), escaped.text)

    const retained = read(exits.replaceAll('\n', eol), 3)
    assert.ok(!retained.paused, retained.text)
    for (const name of ['nullable_return', 'nullable_break', 'nullable_continue',
      'question', 'caught', 'branching', 'nested', 'implicit', 'unknown']) {
      const start = retained.text.indexOf(`func ${name}(`)
      assert.ok(start >= 0, retained.text)
      const end = retained.text.indexOf('\nfunc ', start)
      const output = retained.text.slice(start, end < 0 ? undefined : end)
      assert.match(output, /onBlockExit\(func\(\)/, output)
    }
  }
}
