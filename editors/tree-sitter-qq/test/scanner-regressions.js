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
  for (const folder of ['selfhost/src', 'selfhost/mir', 'selfhost/mir2', 'std']) {
    const dir = path.join(repo, folder)
    const files = fs.readdirSync(dir, { withFileTypes: true })
      .filter(entry => entry.isFile() && entry.name.endsWith('.qq'))
      .map(entry => path.join(dir, entry.name)).sort()
    assert.ok(files.length, `No qq sources in ${dir}`)
    // The pinned CLI marks a recovered CST root. Only clean trees start with a plain source_file line.
    // Match LF-delimited rows. Unicode line separators can occur inside token text.
    const batchSize = 16
    for (let i = 0; i < files.length; i += batchSize) {
      const batch = files.slice(i, i + batchSize)
      const result = parseWithParser(parser, ['--cst', '--no-ranges', ...batch])
      const roots = result.stdout?.match(/(?:^|\n)source_file(?=\r?\n)/g)
      if (!result.error && result.status === 0 && roots?.length === batch.length) continue
      const rows = output(query(parser, errors, batch))
      // A clean query prints one line per path. Errors add captures and the CLI silently skips missing files.
      assert.equal(rows, batch.join('\n') + '\n')
    }
    console.log(`Parsed ${files.length} files in ${folder}`)
  }
}

module.exports = function checkScanner(parser, file) {
  function parse(text, ...args) {
    fs.writeFileSync(file, text)
    const tree = output(parseWithParser(parser, [file, ...args]))
    assert.doesNotMatch(tree, /\b(ERROR|MISSING)\b/)
    return tree
  }

  parse(source)

  // Inside a group, continuing after a colon must keep one argument
  // and preserve the distinction between a statement block and a record.
  const continued = [
    'apply(f Fn() uint uses alloc) uint uses alloc: f()',
    'size() uint uses alloc: apply(||:',
    'f"{1}".len)',
    'bump(p *uint,ok bool) uint: (match ok { true:',
    '{ *p+=2',
    '  *p }',
    '  false: 0 })',
    'read(p *uint,ok bool) uint: (match ok:',
    '_: *p)',
  ].join('\n')
  const grouped = parse(continued, '--no-ranges')
  assert.equal(grouped, parse(continued.replaceAll(':\n', ': '), '--no-ranges'))
  assert.match(grouped, /\(format_string\b/)

  // Inline branches own the same assignments and updates as indented ones.
  const inline = [
    'probe(ok bool)!bad: if !ok: fail bad',
    'update(ok bool) uint:',
    ' n=0',
    ' if !ok: n=4',
    ' if ok: n=1',
    ' elif !ok: n+=2',
    ' else: n++',
    ' probe(ok) !bad: n=3',
    ' probe(ok) catch bad: n--',
    ' n',
  ].join('\n')
  const indented = parse(inline.replaceAll(': n', ':\n  n'), '--no-ranges')
  assert.equal(parse(inline, '--no-ranges'), indented)
  const edited = inline.replace('n=4', 'n')
  assert.equal(parse(edited, '--no-ranges', '--edits', '3,10 0 =4'), indented)
  const braced = inline.replace('!bad: n=3', '!bad: {n=3}')
  assert.equal(parse(braced, '--no-ranges'), indented)

  // Dedents make the handler boundaries explicit. Inlining must preserve them, including nested calls.
  const handlers = [
    'pair(ok bool) uint!a|b: if ok: fail a else: fail b',
    'first() uint!a: fail a',
    'second() uint!b: fail b',
    'check(ok bool) uint:',
    ' a=pair(ok) !a:',
    '  if ok: 1 else: 2',
    ' !b:',
    '  3',
    ' b=pair(ok) !a:',
    '  (second() !b: 4)',
    ' !b:',
    '  5',
    ' c=first() catch a:',
    '  second() !b: 6',
    ' d=if ok: 0 else:',
    '  second() !b: 7',
    ' pair(ok) !a:',
    '  return a+b',
    ' !b:',
    '  return c+d',
  ].join('\n')
  const compact = handlers.replace(/\n  |\n (?=!)/g, ' ')
  const expected = parse(handlers, '--no-ranges')
  assert.equal(parse(compact, '--no-ranges'), expected)
  const last = compact.lastIndexOf(' !b:')
  assert.equal(parse(compact.slice(0, last), '--no-ranges', '--edits', last + ' 0' + compact.slice(last)), expected)

  // Long chains must keep their common target when the parser merges competing branches.
  for (const body of ['2', 'if ok: 1 else: 2', 'return 3']) {
    const arms = Array.from({ length: 16 }, (_, i) => ' !t' + i + ': ' + body)
    const tree = parse('pick(ok bool) uint: pair()' + arms.join(''), '--no-ranges')
    assert.deepEqual(tree.match(/\b(?:catch_expression|call_expression)\b/g),
      [...arms.map(() => 'catch_expression'), 'call_expression'])
  }

  // Both handlers belong to the call in the last match arm, even at the end of the buffer.
  for (const separator of [':', ' =>']) {
    const arm = '_' + separator + ' pair(ok) !a: 1 !b: 2'
    for (const suffix of [': ' + arm, ': ' + arm + '\n', ' {' + arm + '}']) {
      const tree = parse('pick(ok bool) uint: match ok' + suffix, '--no-ranges')
      assert.deepEqual(tree.match(/\b(?:match_arm|catch_expression|call_expression)\b/g),
        ['match_arm', 'catch_expression', 'catch_expression', 'call_expression'])
    }
  }

  // A branch in an inline handler can open the only indented block before the next handler.
  for (const branch of ['match ok:\n  _: 1', 'if ok:\n  3\n else:\n  4']) {
    const start = 'pick(ok bool) uint:\n pair(ok) !a:'
    const end = '\n !b: 2'
    const nested = start + ' ' + branch + end
    const expanded = start + '\n  ' + branch.replaceAll('\n', '\n ') + end
    assert.equal(parse(nested, '--no-ranges'), parse(expanded, '--no-ranges'))
  }

  // A space before the constructor fields does not separate a trailing member access.
  const members = [
    'read(ok bool) bool:',
    ' active=Flag {ok}.active',
    ' if !active {return false}',
    ' Pair<Flag> {Flag{ok}}.value.active',
    'off() bool: Flag {false}.active',
    'fallback() Flag: read() catch Flag {true}',
    'field() bool: probe() catch Flag {true}.active',
    'tag() bool: probe() !missing: Flag {false}.active',
  ].join('\n')
  const compactMembers = members.replaceAll('Flag {', 'Flag{').replace('> {', '>{')
  assert.equal(parse(members, '--no-ranges'), parse(compactMembers, '--no-ranges'))
  // In a call without a comma the brace can instead start another argument.
  const callWithSpace = 'read(a uint) uint: add(a {3})'
  const spacedArguments = parse(callWithSpace, '--no-ranges')
  assert.equal(spacedArguments, parse(callWithSpace.replace('a {', 'a, {'), '--no-ranges'))
  const dot = members.indexOf('.active')
  assert.equal(parse(members.replace('.active', ''), '--edits', dot + ' 0 .active'), parse(members))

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
