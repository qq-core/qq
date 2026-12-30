const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { parse, query, output } = require('./parser-cli')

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

  output(parse(parser, [file]))

  function captures(name, grouped = false) {
    const scm = path.join(parser.root, 'queries', name + '.scm')
    const rows = output(query(parser, scm, [file]))
    const pattern = /capture: (?:\d+ - )?([\w.]+), start: \((\d+), \d+\), end: \((\d+), \d+\)(?:, text: `([^`]+)`)?/g
    const matches = rows.split(/^ +pattern: \d+/m).map(row =>
      Array.from(row.matchAll(pattern), ([, tag, start, end, text]) => ({ tag, start, end, text })))
    return (capture, key = 'text') => {
      const groups = matches.map(group => group.filter(m => m.tag === capture).map(m => m[key])).filter(g => g.length)
      return grouped ? groups : groups.flat()
    }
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
  // A modifier can itself be a field name before an explicit type.
  fs.writeFileSync(file, [
    'struct Row: pkg readonly item Leaf, readonly Leaf[2], pkg uint',
    'read(cb Fn() uint!bad(uint),f OwnedFn() uint) uses ..cb: _=f',
    'keep(row Row) uint: row.readonly[0].n',
  ].join('\n'))
  output(parse(parser, [file]))
  const names = captures('highlights')
  assert.deepEqual(names('keyword'), ['struct', 'pkg', 'readonly', 'uses'])
  assert.deepEqual(names('property'), ['item', 'readonly', 'pkg', 'readonly', 'n'])
  assert.deepEqual(names('variable.parameter'), ['cb', 'f', 'cb', 'row'])
  assert.deepEqual(names('constant'), ['bad'])
  assert.deepEqual(names('type').filter(t => t.endsWith('Fn')), ['Fn', 'OwnedFn'])

  fs.writeFileSync(file, 'pick(): _=Box<uint>{cb=identity<uint>, other=util.convert<uint>, n=count<uint>()}')
  output(parse(parser, [file]))
  const generic = captures('highlights')
  assert.deepEqual(generic('function'), ['pick', 'identity', 'convert', 'count'])
  assert.deepEqual(generic('function.call'), ['count'])
  assert.ok(generic('type').includes('Box'))

  // A discarded slot must not hide the name beside it.
  fs.writeFileSync(file, [
    'enum Pair: Both(uint,uint)',
    'pick(_ uint,p Pair) uint:',
    ' match p:',
    '  .Both(a,_): a',
    'main() uint:',
    ' n,_=(',
    '  1,',
    '  2',
    ' )',
    ' for _,v in [3,4]: n+=v',
    ' pick(0,Pair.Both(n,2))',
  ].join('\n'))
  output(parse(parser, [file]))
  const locals = captures('locals')
  assert.deepEqual(locals('local.definition'), ['p', 'a', 'n', 'v'])
  assert.ok(!locals('local.reference').includes('_'))
  assert.ok(captures('folds')('fold', 'start').includes('5'))

  fs.writeFileSync(file, [
    'read(p ?(uint,uint,uint)) uint:',
    ' let first,_,last=p else: return 0',
    ' first+last',
  ].join('\n'))
  output(parse(parser, [file]))
  const guard = captures('locals')
  assert.deepEqual(guard('local.definition'), ['p', 'first', 'last'])
  assert.ok(!guard('local.reference').includes('_'))

  // The indent belongs to the first field, even past blank and comment lines.
  fs.writeFileSync(file, 'struct Data:\n\n /// Number of entries.\n readonly Count: uint\npkg read(): return\n')
  output(parse(parser, [file]))
  const fields = captures('highlights')
  assert.deepEqual(fields('keyword'), ['struct', 'readonly', 'pkg', 'return'])
  assert.deepEqual(fields('property'), ['Count'])
  assert.deepEqual(fields('function'), ['read'])

  // One inner selection should span every statement, including those after a separator.
  fs.writeFileSync(file, [
    'demo(n uint) uint:',
    ' f=|x uint|x+1',
    ' g=|| {a=f(n);a+2}',
    ' if n==0: f(1)',
    ' elif n==1: g()',
    ' else:',
    '  match n:',
    '   2:',
    '    b=g()',
    '    b+3',
    '   _ => {c=f(4);c+5}',
  ].join('\n'))
  output(parse(parser, [file]))
  const objects = captures('textobjects', true)
  assert.deepEqual(objects('function.inner').slice(1), [['x+1'], ['a=f(n)', 'a+2']])
  assert.deepEqual(objects('conditional.inner', 'start').flat(), ['3', '4', '5', '7', '10'])
  assert.deepEqual(objects('block.inner').filter(group => group.length === 2), [['b=g()', 'b+3'], ['c=f(4)', 'c+5']])

  // packed is only a keyword before struct, elsewhere it stays an identifier.
  fs.writeFileSync(file, [
    'packed struct Padded: packed uint',
    'pkg packed(packed uint) uint: packed',
    'call_packed(n uint) uint: packed(n)',
  ].join('\n'))
  output(parse(parser, [file]))
  const packed = captures('highlights')
  assert.deepEqual(packed('keyword'), ['packed', 'struct', 'pkg'])
  assert.deepEqual(packed('property'), ['packed'])
  assert.deepEqual(packed('function'), ['packed', 'call_packed', 'packed'])
  assert.deepEqual(packed('function.call'), ['packed'])

  console.log('editor queries distinguish entry points, calls, names, operators and nested suites')
}
