const assert = require('node:assert/strict')

const source = `main() uses io:
  values=[2,3]
  total=0
  for _, value in values:
    total+=value
  for index, _ in values:
    total+=10+index
  for _, _ in values:
    total+=1
  print_u(total)
`

function checkArrayIteration(read, preview) {
  const fixture = `neighbors(cell,stride uint) uint:
 out=0
 for next in [
  cell-1, // λ left
  cell+1,
  cell-stride,
  cell+stride
 ]:
  out+=next
 out
count(flag bool) uint:
 out=0
 for enabled in [true,false,flag]:
  if enabled: out++
 out
next(input ?uint) ?uint: input
collect(input ?uint) uint:
 out=0
 while current=next(input):
  for item in [current-1,current+1]: out+=item
  break
 out
unknown<T>(value T):
 for item in [value,value]: _=item
constant_expression():
 for item in [2-1]: _=item
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const result = read(source, 3)
    const { sites, ...view } = result
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, 3), view)
    assert.deepEqual(read(source, 3), result)
    assert.match(view.text, /range \[\.\.\.\]uint\{\s*cell\s*-\s*1,/)
    assert.match(view.text, /range \[\.\.\.\]uint\{current\s*-\s*1, current\s*\+\s*1\}/)
    assert.match(view.text, /range \[\.\.\.\]bool\{true, false, flag\}/)
    assert.match(view.text, /range \[\.\.\.\]auto\{value, value\}/)
    assert.match(view.text, /range \[\.\.\.\]auto\{2\s*-\s*1\}/)
    const line = (text, at) => text.slice(0, at).split('\n').length
    for (const spelling of ['cell-1', 'cell+1', 'cell-stride', 'cell+stride']) {
      const from = source.indexOf(spelling)
      const matches = sites.filter(site => site.start === from)
      assert.equal(matches.length, 1, spelling)
      assert.equal(view.lines[line(view.text, matches[0].at) - 1], line(source, from), spelling)
    }
  }
}

function checkLiteralStringIteration(read, preview) {
  const fixture = String.raw`// Keep each literal on its source row 🚀
show(label str):
 for value in [
  "", "東京🚀",
  "\x00\x7f\xc3", // invalid UTF-8 is still a byte string
  "q\"uote", "b\\slash", "line\nend",
  "\xff\xef\xbb\xbf"
 ]: _=value
 for i, value in ["café", "last"]: { _=i; _=value }
 for string in ["binder"]: _=string
 for value in ["variable", label]: _=value
 for value in ["mixed", true]: _=value
 for value in [f"{label}"]: _=value
 for value in ["\xef\xbb\xbf"]: _=value
typed<string>(seed string):
 for value in ["parameter"]: _=value
shadow(string uint):
 for value in ["local"]: _=value
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const result = read(source, 3)
    const { sites, ...view } = result
    assert.ok(!view.mixed && !view.paused, view.text)
    assert.deepEqual(preview(source, 3), view)
    assert.deepEqual(read(source, 3), result)
    assert.match(view.text, /range \[\.\.\.\]string\{\s*"", "東京🚀",/)
    assert.match(view.text, /for i, value := range \[\.\.\.\]string\{"café", "last"\}/)
    assert.match(view.text, /for _, string := range \[\.\.\.\]string\{"binder"\}/)
    for (const value of ['variable', 'mixed', 'parameter', 'local', '\ufeff']) {
      assert.ok(view.text.includes('range [...]auto{"' + value + '"'), view.text)
    }
    assert.match(view.text, /range \[\.\.\.\]auto\{fmt\.Sprintf\(/)
    const binder = source.indexOf('string in')
    const binderLinks = sites.filter(site => site.start === binder)
    assert.equal(binderLinks.length, 1, view.text)
    assert.equal(binderLinks[0].value, 'string')
    assert.equal(view.lines[row(view.text, binderLinks[0].at) - 1], row(source, binder))
    for (const literal of ['""', '"東京🚀"', '"café"', '"last"',
      '"\\x00\\x7f\\xc3"', '"q\\"uote"', '"b\\\\slash"', '"line\\nend"', '"\\xff\\xef\\xbb\\xbf"']) {
      const at = source.indexOf(literal)
      assert.ok(at >= 0, literal)
      const links = sites.filter(site => site.start === at)
      assert.equal(links.length, 1, literal)
      assert.equal(links[0].value, literal)
      assert.equal(view.lines[row(view.text, links[0].at) - 1], row(source, at), literal)
    }
  }
  for (const declaration of ['struct string: tag uint', 'import std/str as string']) {
    const { text, mixed, paused } = read(declaration + '\nprobe():\n for value in ["shadowed"]: _=value\n', 3)
    assert.ok(!mixed && !paused, text)
    assert.match(text, /range \[\.\.\.\]auto\{"shadowed"\}/)
  }
}

module.exports = function checkPairLoop(read, preview, style) {
  if (style === 3) {
    checkArrayIteration(read, preview)
    return checkLiteralStringIteration(read, preview)
  }
  if (style !== 2) return
  const result = read(source, style)
  const { sites, ...view } = result
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  assert.deepEqual(read(source, style), result)

  const pairs = [
    ['_, value', '[, value]'],
    ['index, _', '[index, ,]'],
    ['_, _', '[, ,]']
  ]
  const line = (text, offset) => text.slice(0, offset).split('\n').length
  for (const [original, rendered] of pairs) {
    assert.ok(view.text.includes('for (const ' + rendered + ' of values.entries())'), view.text)
    let start = source.indexOf('for ' + original) + 4
    for (const name of original.split(', ')) {
      const matches = sites.filter(site => site.start === start)
      assert.equal(matches.length, 1, original)
      const [site] = matches
      assert.equal(site.sourceValue ?? site.value, name)
      assert.equal(site.value, name === '_' ? ',' : name)
      assert.equal(site.symbol, name !== '_')
      assert.equal(view.lines[line(view.text, site.at) - 1], line(source, start))
      start += name.length + 2
    }
  }
  const values = []
  new Function('print_u', view.text + '\nmain()')(value => values.push(value))
  assert.deepEqual(values, [28])
}
