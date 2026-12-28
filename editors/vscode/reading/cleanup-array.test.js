const assert = require('node:assert/strict')

const handles = `struct Handle: value uint
Handle.close() uses io: print_u(value)
`
const source = `// Close array elements in reverse without changing the list 🪴
${handles}observe(n uint) uint uses io:
 print_u(n)
 n
probe(flag bool) uint uses io:
 defer print_u(90)
 use values=[
  Handle{observe(7)}, // First slot
  Handle{observe(8)}
 ]
 defer print_u(91)
 if flag: return values[0].value
 return values[1].value
single() uint uses io:
 use lone=[Handle{11}]
 return lone[0].value
discard() uses io:
 use unused=[Handle{13},Handle{14}]
main() uses io:
 print_u(probe(true))
 print_u(probe(false))
 print_u(single())
 discard()
`

const sourceFallbacks = [
  `${handles}replace() uses io:
 use values=[Handle{7},Handle{8}]
 values[1]=Handle{9}
 print_u(values[0].value)
`,
  `${handles}write_field() uses io:
 use values=[Handle{7},Handle{8}]
 values[1].value=9
`,
  `${handles}change(h *Handle): h.value=9
borrow() uses io:
 use values=[Handle{7},Handle{8}]
 change(&values[1])
`,
  `${handles}missing() uint!empty: fail empty
partial() uint!empty uses io:
 use values=[Handle{7},Handle{missing()?}]
 values[0].value
main() uses io:
 print_u(partial() !empty: 99)
`,
  `${handles}make(n uint) Handle: Handle{n}
mixed_constructor() uint uses io:
 use values=[Handle{7},make(8)]
 values[0].value
`,
  `${handles}loop(flag bool) uint uses io:
 use values=[Handle{7},Handle{8}]
 while flag:
  return values[0].value
 values[1].value
`,
]

function checkRows(input, view, sites) {
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  assert.equal(view.text.split('\n').length, view.lines.length)
  for (const site of sites) assert.equal(view.lines[row(view.text, site.at) - 1], row(input, site.start), site.value)
}

module.exports = function checkCleanupArray(read, preview, style) {
  for (const eol of ['\n', '\r\n']) {
    const input = source.replaceAll('\n', eol)
    const { sites, ...view } = read(input, style)
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(input, style), view)
    checkRows(input, view, sites)
    assert.doesNotMatch(view.text, /closing\(\[|\.use\(\[|using lone/)
    const closer = style === 1 ? /for item in items\.__reversed__\(\):\s+item\.close\(\)/g :
      /for \(let i = items\.length; i > 0;\) \$close\$Handle\.call\(items\[--i\]\)/g
    assert.equal([...view.text.matchAll(closer)].length, 3, view.text)
    for (const name of ['values', 'lone', 'unused']) {
      assert.equal(sites.filter(site => site.start === input.indexOf(`use ${name}=`) + 4).length, 1, view.text)
    }
    for (const raw of sourceFallbacks) {
      const snippet = raw.replaceAll('\n', eol)
      const { sites: links, ...fallback } = read(snippet, style)
      assert.ok(fallback.mixed && !fallback.paused, fallback.text)
      assert.deepEqual(preview(snippet, style), fallback)
      assert.match(fallback.text, /qq \|  use values=\[Handle/)
      assert.doesNotMatch(fallback.text, closer)
      checkRows(snippet, fallback, links)
    }
  }
}

module.exports.source = source
module.exports.sourceFallbacks = sourceFallbacks
