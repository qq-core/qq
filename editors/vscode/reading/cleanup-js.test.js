const assert = require('node:assert/strict')
const { stripTypeScriptTypes } = require('node:module')

const source = `// Initializers and cleanup follow source order 🪴
struct Handle: left,right uint
Handle.close() uses io: print_u(left*10+right)
struct Spare: value uint
Spare.close() uses io: print_u(value+50)
tap(n uint) uint uses io:
 print_u(n)
 n
make(n uint) Handle uses io: Handle{tap(n),tap(n+1)}
checked(n uint) Handle!bad uses io:
 if n==0: fail bad
 make(n)
direct() uses io:
 use first=Handle{
  tap(1), // Left slot
  tap(2)
 }
 print_u(first.left+first.right)
interleaved() uses io:
 defer print_u(90)
 use outer=make(3)
 close=91
 defer print_u(close)
 use next=Spare{tap(5)}
 outer.right=8
 print_u(outer.left+next.value)
guarded(n uint) uint uses io:
 defer print_u(94)
 use kept=checked(n) !bad:
  print_u(95)
  return 0
 kept.left
manual(value Handle) uses io: value.close()
main() uses io:
 direct()
 interleaved()
 print_u(guarded(0))
 print_u(guarded(6))
 manual(Handle{7,8})
 manual(Handle{tap(9)})
`

module.exports = function checkJavaScriptClosers(read, preview) {
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const input = source.replaceAll('\n', eol)
    const { sites, ...view } = read(input, 2)
    const { text, lines } = view
    assert.ok(!view.mixed && !view.paused, text)
    assert.deepEqual(preview(input, 2), view)
    assert.equal(lines.length, text.split('\n').length)
    for (const site of sites) assert.equal(lines[row(text, site.at) - 1], row(input, site.start), site.value)
    assert.match(text, /function \$close\$Handle\(this: Handle\)/)
    assert.match(text, /function \$close\$Spare\(this: Spare\)/)
    assert.match(text, /const first = \w+\.adopt\([\s\S]*left: tap\(1\)[\s\S]*right: tap\(2\)[\s\S]*item => \$close\$Handle\.call\(item\)\)/)
    assert.match(text, /\$close\$Handle\.call\(value\)/)
    assert.match(text, /const kept = \w+\.adopt\(qq_resource\d+, item => \$close\$Handle\.call\(item\)\)/)
    assert.match(text, /manual\(\{ left: tap\(9\), right: 0 \} as Handle\)/)
    assert.doesNotMatch(text, /new (?:Handle|Spare)\(/)
    for (const { index } of input.matchAll(/(?:use |\.)\b(?:first|outer|next|kept|close)(?=[=(])/g)) {
      assert.equal(sites.filter(site => site.start === index + (input[index] === '.' ? 1 : 4)).length, 1, text)
    }
    for (const hit of text.matchAll(/(item => )\$close\$|(?:left|right): (?=tap\([12]\))/g)) {
      const at = hit.index + (hit[1]?.length ?? 0)
      assert.ok(!sites.some(site => site.at === at), text)
    }

    if (typeof DisposableStack === 'function' && stripTypeScriptTypes) {
      const values = []
      const script = stripTypeScriptTypes(text)
      new Function('print_u', script + '\nmain()')(value => values.push(value))
      assert.deepEqual(values, [1, 2, 3, 12, 3, 4, 5, 8, 55, 91, 38, 90, 95, 94, 0, 6, 7, 67, 94, 6, 78, 9, 90])
    }
  }

  const foreign = `import workspace/resource as remote
struct Handle: n uint
Handle.close() {}
identity<Handle>(x Handle) Handle: x
from_workspace(input remote.Handle) uses io:
 use direct=remote.Handle{1}
 use opened=remote.open()
 use generic=identity(remote.Handle{3})
 input.close()
`
  const { sites, ...view } = read(foreign, 2)
  assert.ok(!view.mixed && !view.paused, view.text)
  assert.deepEqual(preview(foreign, 2), view)
  assert.match(view.text, /using direct = new remote\.Handle\(1\)/)
  assert.match(view.text, /using opened = remote\.open\(\)/)
  assert.match(view.text, /using generic = identity\(new remote\.Handle\(3\)\)/)
  assert.match(view.text, /input\.close\(\)/)
  assert.doesNotMatch(view.text, /\.adopt\(/)
}
