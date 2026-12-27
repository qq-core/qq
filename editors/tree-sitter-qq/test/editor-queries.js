const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { parse, query } = require('./parser-cli')

module.exports = function checkEditorQueries(parser, file) {
  fs.writeFileSync(file, [
    'packed struct Counter: value uint',
    'Counter.main() uint: value',
    'main() uint uses trap:',
    ' use values=vec.new<uint>()',
    ' for i..2:',
    '  values.push(i)',
    ' k=values[0]',
    ' if k < 1:',
    '  k+=1',
    ' _=fallible() catch { bad: 0 }',
    ' _=other.assert(k)',
    ' return k',
    'test r"raw case":',
    ' (assert)(true)',
    'test "quoted case": assert(true)',
    '',
  ].join('\n'))

  function output(result) {
    if (result.error) throw result.error
    assert.equal(result.status, 0, result.stderr || result.stdout)
    return result.stdout
  }
  output(parse(parser, [file]))

  function captures(name) {
    const scm = path.join(parser.root, 'queries', name + '.scm')
    const rows = output(query(parser, scm, [file]))
    const pattern = /capture: (?:\d+ - )?([\w.]+), start: \((\d+), \d+\), end: \((\d+), \d+\)(?:, text: `([^`]+)`)?/g
    const all = Array.from(rows.matchAll(pattern), ([, tag, start, end, text]) => ({ tag, start, end, text }))
    return (capture, key = 'text') => all.filter(m => m.tag === capture).map(m => m[key])
  }

  const highlight = captures('highlights')
  assert.deepEqual(highlight('keyword.control'), ['for', 'if', 'catch', 'return'])
  assert.ok(highlight('keyword').includes('return'))
  assert.deepEqual(highlight('function.builtin'), ['assert', 'assert'])
  assert.deepEqual(highlight('attribute'), ['trap'])
  assert.deepEqual(captures('runnables')('run', 'start'), ['2', '12', '14'])
  assert.deepEqual(captures('outline')('name'), ['Counter', 'main', 'main', 'r"raw case"', '"quoted case"'])
  assert.deepEqual(captures('locals')('local.definition'), ['values', 'i', 'k'])

  const brackets = captures('brackets')
  assert.deepEqual(brackets('open').filter(x => x === '<'), ['<'])
  assert.equal(brackets('open').length, brackets('close').length)
  assert.deepEqual(captures('textobjects')('function.outer', 'start'), ['1', '2', '12', '14'])
  for (const [name, tag] of [['indents', 'indent'], ['folds', 'fold']]) {
    const rows = captures(name)
    const ends = rows(tag, 'end')
    const spans = rows(tag, 'start').map((start, i) => [start, ends[i]]).filter(([a, b]) => a !== b)
    assert.deepEqual(spans, [['2', '11'], ['4', '5'], ['7', '8'], ['12', '13']])
  }
  console.log('editor queries distinguish entry points, calls, names, operators and nested suites')
}
