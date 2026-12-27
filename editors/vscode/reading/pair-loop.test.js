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

module.exports = function checkPairLoop(read, preview, style) {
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
