const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { parse: parseWithParser, query, withParser, output } = require('./parser-cli')

const root = path.resolve(__dirname, '..')
const trailing = ['']
for (let width = 1; width <= 3; width++) {
  for (let bits = 0; bits < (1 << width); bits++) {
    trailing.push(Array.from({ length: width }, (_, i) => bits & (1 << i) ? '\t' : ' ').join(''))
  }
}
for (let bits = 0; trailing.length < 28; bits++) {
  trailing.push(Array.from({ length: 4 }, (_, i) => bits & (1 << i) ? '\t' : ' ').join(''))
}
const layoutCases = trailing.map((suffix, i) => [
  `layout_${i}() uint:`,
  ' match 1:',
  `  0: 1${suffix}`,
  '  1: 2',
].join('\n'))
const source = [
  'cast_before_eof(x uint) bool:',
  ' x as uint < 10',
  'cast_before_later_gt(x uint,y uint) bool:',
  ' x as uint < 10',
  ' y > 2',
  'cast_function_target(x uint) Box<fn() -> uint>:',
  ' x as Box<fn() -> uint>',
  'match_trailing(x uint) uint:',
  ' match x {',
  '  0: 1,',
  '  1: 2,',
  ' }',
  'match_trailing_layout(x uint) uint:',
  ' match x:',
  '  0: 1,',
  '',
  ...layoutCases,
].join('\n')

function checkSources(parser) {
  const checkout = process.env.QQ_TREE_SITTER_SOURCE_ROOT
  const repo = path.resolve(checkout || path.join(root, '../..'))
  if (!checkout && !fs.existsSync(path.join(repo, 'selfhost/src/lex.qq'))) return

  // The CLI can report success for a recovered tree with nested errors.
  const errors = path.join(path.dirname(parser.library), 'errors.scm')
  fs.writeFileSync(errors, '[(ERROR) (MISSING)] @error\n')
  for (const folder of ['selfhost/src', 'std']) {
    const dir = path.join(repo, folder)
    const files = fs.readdirSync(dir, { withFileTypes: true })
      .filter(entry => entry.isFile() && entry.name.endsWith('.qq'))
      .map(entry => path.join(dir, entry.name)).sort()
    assert.ok(files.length, `No qq sources in ${dir}`)
    // The pinned CLI marks a recovered CST root. Only clean trees start with a plain source_file line.
    // Keep each output below the buffer limit and run the slower error query only for suspect batches.
    for (let i = 0; i < files.length; i += 8) {
      const batch = files.slice(i, i + 8)
      const result = parseWithParser(parser, ['--cst', '--no-ranges', ...batch])
      const roots = result.stdout?.match(/^source_file$/gm)
      if (!result.error && result.status === 0 && roots?.length === batch.length) continue
      const rows = output(query(parser, errors, batch))
      // A clean query prints one line per path. Errors add captures and the CLI silently skips missing files.
      assert.equal(rows, batch.join('\n') + '\n')
    }
    console.log(`Parsed ${files.length} files in ${folder}`)
  }
}

module.exports = function checkScanner(parser, file) {
  function parse(text) {
    fs.writeFileSync(file, text)
    const tree = output(parseWithParser(parser, [file]))
    assert.doesNotMatch(tree, /\b(ERROR|MISSING)\b/)
    return tree
  }

  parse(source)

  // Exercise the scanner with every type and effect in the editor vocabulary.
  const highlightsQuery = fs.readFileSync(path.join(root, 'queries/highlights.scm'), 'utf8')
  const types = highlightsQuery.match(/#any-of\? @type\.builtin([^)]+)/)[1].match(/\w+/g)
  const fields = parse(types.map((type, i) =>
    `struct Fields_${i}: readonly ${type}, pkg ${type}, pkg readonly value ${type}`).join('\n'))
  assert.equal((fields.match(/\(field_modifier\b/g) || []).length, 2 * types.length)
  assert.equal((fields.match(/\(field_declaration\b/g) || []).length, 3 * types.length)

  const grammar = fs.readFileSync(path.join(root, 'grammar.js'), 'utf8')
  const effects = grammar.match(/^ +effect: .*?choice\(([^)]+)/m)[1].match(/\w+/g)
  const callbacks = parse(effects.map((effect, i) => {
    const first = effect === 'io' ? 'mem' : 'io'
    return `run_${i}(cb Fn() uint uses ${first},${effect},${effect} uint) uint uses ..cb: cb()`
  }).join('\n'))
  assert.equal((callbacks.match(/\(effect\b/g) || []).length, 2 * effects.length)
  assert.equal((callbacks.match(/\(parameter\b/g) || []).length, 2 * effects.length)

  const comparison = parse('main(a,b,c,d uint) uint:\n f(a as uint<b, c > d)\n')
  const ambiguous = parse([
    'main(a,b,c,d uint) uint:',
    ' f(a as uint<b, c > -1)',
    ' f(a as uint<b, c > (d + 1))',
    ' f(a as uint<b, c > !d)',
    ' f(a as uint<b, c > ~d)',
    ' f(a as uint<b, c > *p)',
    ' f(a as uint<b, c > "a")',
  ].join('\n'))
  const operators = parse([
    'main(a,b,c,d uint) uint:',
    ' f(a as uint<b, c >= d)',
    ' f(a as uint<b, c >> d)',
    ' f(a as uint<b,',
    '   c >= d)',
    ' f(a as uint<b,',
    '   c >> d)',
  ].join('\n'))
  for (const tree of [comparison, ambiguous, operators]) assert.doesNotMatch(tree, /\btype_arguments\b/)

  // Inspect the recovery tree even if the CLI reports a syntax error.
  fs.writeFileSync(file, 'main(a,b,c,d uint) uint:\n f(a as uint<b, c > d=1)\n')
  const invalid = parseWithParser(parser, [file])
  if (invalid.error) throw invalid.error
  assert.match(invalid.stdout, /\(source_file/)
  assert.doesNotMatch(invalid.stdout, /\btype_arguments\b/)

  const generic = parse('id<T>(x T) T: x\nmain(x Box<uint>) Box<uint>: id<Box<uint>>(x)\n')
  assert.ok((generic.match(/\btype_arguments\b/g) || []).length >= 3, generic)
  const values = parse([
    'factory<T>(bad bool) (fn(T) T!stop):',
    ' if bad: return reject<T>',
    ' identity<T>',
    'pair() uint: apply(identity<uint>,identity<uint>)',
    'pick<T>() (fn(T) T):',
    ' cb=identity<T> // a function value',
    ' identity<T>',
  ].join('\n'))
  assert.equal((values.match(/\(generic_expression\b/g) || []).length, 6, values)
  const specialized = parse('wrap(): _=identity<fn(uint) uint!red|blue>(one)\n')
  assert.match(specialized, /\(function_type[\s\S]*\(error_set/)
  const comparisons = parse('less(a,b,c,d uint) bool: both(a<b,c > d)\n')
  assert.doesNotMatch(comparisons, /\btype_arguments\b/)
  const withBlock = parse([
    'struct Point: x uint',
    'main(p Point) uint: match true { true: { with(p); x }, false: 0 }',
  ].join('\n'))
  assert.doesNotMatch(withBlock, /\brecord\b/)
  assert.match(withBlock, /\bblock\b/)
  const scopedBlocks = parse([
    'struct ScopedKeywords: x,with uint',
    'use_block() uint: match true { true: { use value = 1; value }, false: 0 }',
    'with_block(p ScopedKeywords) uint: match true { true: { with(p); x }, false: 0 }',
    'record_keywords() ScopedKeywords: ScopedKeywords{with: 1}',
  ].join('\n'))
  assert.equal((scopedBlocks.match(/\brecord\b/g) || []).length, 1, scopedBlocks)
  assert.ok((scopedBlocks.match(/\bblock\b/g) || []).length >= 2, scopedBlocks)

  function captures(name, example) {
    const queryFile = path.join(root, 'queries', name + '.scm')
    return output(query(parser, queryFile, [path.join(root, 'test', name, example)]))
  }
  const tags = captures('tags', 'navigation.qq')
  assert.doesNotMatch(tags, /reference\.type[^\n]*text: `(?:uint|int)`/)
  console.log('layout spacing, generic comparisons and builtin type tags stay precise')

  const highlights = captures('highlights', 'calls.qq')
  const calls = [...highlights.matchAll(/ - function\.call,[^\n]*text: `([^`]+)`/g)].map(match => match[1]).sort()
  assert.deepEqual(calls, ['identity', 'min_u', 'new', 'plain', 'plain', 'read', 'read'])
  assert.match(highlights, / - property, start: \(11, 16\), end: \(11, 21\), text: `value`/)
  require('./editor-queries')(parser, file)
  checkSources(parser)
}

if (require.main === module) withParser(module.exports)
