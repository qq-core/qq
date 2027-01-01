const assert = require('node:assert/strict')
const rowAt = (text, at) => text.slice(0, at).split('\n').length

function checkGuardPayload(read, style) {
  // The alias was created outside the arm, before x changed type.
  if (style !== 3) {
    for (const [outer, inner, python, js] of [
      ['str', '[]byte', /byte_len\(copy\) \+ len\(qq_option\d+\)/, 'byteLength(copy) + x.length'],
      ['[]byte', 's.Buf', /len\(copy\) \+ byte_len\(qq_option\d+\)/, 'copy.length + byteLength(x)']
    ]) {
      const source = `import std/str as s
probe(x ${outer}, item ?${inner}) uint uses alloc:
 copy=x
 if x=item: return copy.len+x.len
 copy.len
`
      const result = read(source, style)
      assert.ok(!result.paused && !result.mixed, result.text)
      if (style === 1) assert.match(result.text, python)
      else assert.ok(result.text.includes(js), result.text)
    }
  }
  const fixture = `pick(calls *uint,value ?uint) ?uint:
 *calls+=1
 value
step(calls *uint,input ?uint) uint:
 let value=pick(calls,
  input) else: // missing
  return 41
 value++
 value
flag(input ?bool) bool:
 let active=input else: return false
 active
at(items []uint,index uint) uint:
 let item=items?[index] else: return 13
 item+1
helper(items []uint,index uint) uint:
 let get_optional=items?[index] else: return 17
 get_optional
unused(input ?uint) uint:
 let ignored=input else: return 19
 18
`
  for (const source of [fixture, fixture.replaceAll('\n', '\r\n')]) {
    const {text, lines, sites, mixed, paused} = read(source, style)
    assert.ok(!mixed && !paused, text)
    const row = (s, at) => s.slice(0, at).split('\n').length
    for (const token of ['value=pick', 'input) else', '41', 'active=input', 'item=items', 'get_optional=items']) {
      const at = source.indexOf(token)
      const matches = sites.filter(s => s.start === at)
      assert.equal(matches.length, 1, token)
      for (const s of matches) assert.equal(lines[row(text, s.at) - 1], row(source, at), token)
      if (style === 3 && token.includes('=')) {
        assert.equal(matches[0].sourceValue, token.split('=')[0])
        assert.match(matches[0].value, /^qq_value\d+$/)
      }
    }
    if (style === 3) {
      assert.match(text, /qq_value\d+ := pick\(\s*calls,\s+input,?\s*\)/)
      assert.match(text, /if (qq_value\d+) == nil \{ \/\/ missing\s+return 41\s+\}\s+value := \*\1/)
      assert.match(text, /active := \*qq_value\d+/)
      assert.match(text, /item := \*qq_value\d+/)
      assert.match(text, /(qq_value\d+) := get_optional\(items, index\)[\s\S]*?get_optional := \*\1/)
      assert.match(text, /ignored := \*qq_value\d+\s+_ = ignored/)
    }
  }
  if (style === 3) {
    const local = read(`struct Row: value ?uint
Row.peek() ?uint: value
read(r Row) uint:
 let n=r.peek() else: return 7
 let m=r.value else: return 11
 n+m
`, style)
    assert.ok(!local.mixed && !local.paused, local.text)
    assert.equal(local.text.split('r.peek()').length, 2)
    assert.match(local.text, /(qq_value\d+) := r\.peek\(\)\s+if \1 == nil \{\s+return 7\s+\}\s+n := \*\1/)
    assert.match(local.text, /(qq_value\d+) := r\.value\s+if \1 == nil \{\s+return 11\s+\}\s+m := \*\1/)
    const hidden = read(`struct Row: value ?uint
read(r Row) ?uint:
 let Optional=r.value else: return none
 typed ?uint=Optional
 typed
`, style)
    assert.ok(hidden.mixed && !hidden.paused, hidden.text)
    assert.match(hidden.text, /qq \| +let Optional=/)
    const generic = read(`pick<str>(value str) ?str: value
step(input uint) uint:
 let value=pick<uint>(input) else: return 1
 value
`, style)
    assert.ok(generic.mixed && !generic.paused, generic.text)
    assert.match(generic.text, /qq \| +let value=pick<uint>\(input\)/)
    for (const source of [
      'probe(nil ?uint) uint:\n let x=nil else: return 1\n x\n',
      'probe<nil>(input ?uint) uint:\n let x=input else: return 1\n x\n',
      'probe(input ?uint) uint:\n let nil=input else: return 1\n nil\n',
      'probe(items [2]uint,i uint) uint:\n let x=items?[i] else: return 1\n x\n'
    ]) {
      const raw = read(source, style)
      assert.ok(raw.mixed && !raw.paused, raw.text)
      assert.match(raw.text, /qq \| +let /)
    }
  }
}

function checkSdkOptions(read) {
  // Both calls return a buffer from a different module.
  const buffer = read(`import std/fs as disk
import std/io: read_stdin
each(path str) uint!open|read uses io alloc:
 use a=disk.read_all(path)?
 use b=read_stdin()?
 n=0
 for x in a.as_str(): n+=x as uint
 for y in b.as_str(): n+=y as uint
 n
`, 3)
  assert.ok(!buffer.mixed && !buffer.paused, buffer.text)
  for (const name of ['a', 'b']) assert.ok(buffer.text.includes('range []byte(' + name + '.as_str())'), buffer.text)

  for (const [imports, params, setup, call] of [
    ['std/str as words', 's str', '', 'words.find(s,s)'],
    ['std/str: find', 's str', '', 'find(s,s)'],
    ['std/json', 's str', ' p=json.parser(s)\n', 'p.peek()'],
    ['std/json as data', 'p data.Parser', ' q=p\n data=0\n', 'q.peek()'],
    ['std/json as data\nstruct Row: parser data.Parser', 'p Row', ' q=p.parser\n data=0\n', 'q.peek()'],
    ['std/json as data\nget(p data.Parser) data.Parser: p', 'p data.Parser', '', 'get(p).peek()'],
    ['std/map: StrMap', 'm *StrMap,s str', '', 'm.get(s)']
  ]) {
    const source = `import ${imports}\nprobe(${params}) uint:\n` +
      `${setup} let value=${call} else: return 0\n value as uint\n`
    const {text, mixed, paused, sites} = read(source, 3)
    assert.ok(!mixed && !paused, text)
    assert.equal(text.split(call.replaceAll(',', ', ')).length, 2, text)
    assert.match(text, /if (qq_value\d+) == nil \{\s+return 0\s+\}\s+value := \*\1/)
    const binding = sites.filter(s => s.start === source.indexOf('value='))
    assert.equal(binding.length, 1, text)
    assert.equal(binding[0].sourceValue, 'value')
  }
  for (const [imports, params, call, setup = ''] of [
    ['std/str as words', 'words T,s str', 'words.find(s,s)'],
    ['std/json: Parser\nstruct Row<Parser>: parser Parser\nstruct Local: x uint\nLocal.peek() ?(uint,uint): (x,x)',
      'p Row<Local>', 'q.peek()', ' q=p.parser\n'],
    ['local/str', 's str', 'str.find(s,s)'],
    ['std/str', 's str', 'str.find(s)'],
    ['std/str', 's str', 'str.split_once(s,s)']
  ]) {
    const source = `import ${imports}\nprobe(${params}) uint:\n${setup} let n=${call} else: return 0\n 1\n`
    const result = read(source, 3)
    assert.ok(result.mixed && !result.paused, result.text)
    assert.match(result.text, /qq \| +let n=/)
  }
}

function checkWhilePayload(read, style) {
  const fixture = `// Keep the next value and the outer cursor separate 🍃
step(items []uint,at *uint) ?uint:
 index=*at
 *at+=1
 items?[index]
collect(items []uint) uint:
 cursor uint=0
 total uint=0
 while cursor=step(items,
  &cursor):
  if cursor==0: continue
  total+=cursor
 total*10+cursor
buckets() uses alloc:
 bag Vec<uint>[2]
 while slot=bag[0].pop():
  if slot==4: break
unused(input ?uint):
 while ignored=input: break
direct() uses alloc:
 bag Vec<uint>
 while value=bag.pop(): break
`
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { text, lines, mixed, paused, sites } = read(source, style)
    assert.ok(!mixed && !paused, text)
    if (style === 3) {
      assert.match(text, /for \{\s+(\w+) := step\(\s*items,\s*&cursor,\s*\)\s+if \1 == nil \{\s+break\s+\}\s+cursor := \*\1/)
      assert.match(text, /if cursor == 0 \{\s+continue[\s\S]*total \+= cursor/)
      assert.match(text, /(\w+) := bag\[0\]\.pop\(\)\s+if \1 == nil \{\s+break\s+\}\s+slot := \*\1/)
      assert.match(text, /ignored := \*qq_option\d+\s+_ = ignored/)
      assert.match(text, /(\w+) := bag\.pop\(\)\s+if \1 == nil \{\s+break\s+\}\s+value := \*\1/)
      for (const token of ['cursor=step', 'slot=bag', 'ignored=input', 'value=bag']) {
        const start = source.indexOf(token)
        const hits = sites.filter(site => site.start === start)
        assert.equal(hits.length, 1, text)
        const [site] = hits
        assert.equal(site.sourceValue, token.split('=')[0])
        assert.match(site.value, /^qq_option\d+$/)
        assert.equal(lines[rowAt(text, site.at) - 1], rowAt(source, start))
      }
    }
  }
  if (style === 3) {
    const shadow = read('bad(nil uint,input ?uint):\n while item=input: break\n', style)
    assert.ok(shadow.mixed && !shadow.paused, shadow.text)
    assert.match(shadow.text, /qq \| +while item=input/)
    // An imported Vec can define a scalar pop. Preserve the unresolved source.
    const unknown = 'import local: Vec\nread(items Vec<uint>[2]):\n while item=items[0].pop(): take(item)\n'
    const unproved = read(unknown, style)
    assert.ok(unproved.mixed && !unproved.paused, unproved.text)
    assert.match(unproved.text, /qq \|  while item=items\[0\]\.pop\(\)/)
    assert.ok(unproved.sites.some(s => s.start === unknown.indexOf('item=')))
    assert.doesNotMatch(unproved.text, /qq_option|== nil/)
    const generic = read(`struct Box:
 items Vec<uint>[1]
 values Vec<?uint>
struct Small: value uint
Small.pop() uint: value
struct Other:
 items Small[1]
 values uint[1]
read<Box>(box Box) uint:
 while item=box.items[0].pop(): return item
 0
read_iter<Box>(box Box) uint:
 total=0
 for bag in box.items:
  while item=bag.pop():
   total+=item
   break
 for input in box.values:
  while item=input:
   total+=item
   break
 total
read_generic<uint>(bag Vec<uint>[2]):
 while item=bag[0].pop(): take(item)
main() uint: read<Other>(Other{[Small{3}],[4]})+read_iter<Other>(Other{[Small{3}],[4]})
`, style)
    assert.ok(generic.mixed && !generic.paused, generic.text)
    for (const expr of ['box.items[0].pop()', 'bag.pop()', 'input', 'bag[0].pop()']) {
      assert.ok(generic.text.includes(`while item=${expr}:`), generic.text)
    }
    assert.doesNotMatch(generic.text, /qq_option|== nil/)
    const withAlias = `// A compass 🧭
import sibling as qq_option4_
format(input ?uint, qq_value4 uint) uses alloc io:
 while item=input:
  puts(f"{qq_option4.value()}")
  puts(f"{qq_option4_.add(qq_value4)}")
  break
`
    for (const eol of ['\n', '\r\n']) {
      const source = withAlias.replaceAll('\n', eol)
      const { text, lines, mixed, paused, sites } = read(source, style)
      assert.ok(!mixed && !paused, text)
      assert.match(text, /qq_option4__ := input/)
      assert.match(text, /\bqq_option4\.value\(\)/)
      assert.match(text, /\bqq_option4_\.add\(qq_value4\)/)
      const start = source.indexOf('item=input')
      const hits = sites.filter(site => site.start === start)
      assert.equal(hits.length, 1, text)
      const [site] = hits
      assert.equal(site.value, 'qq_option4__')
      assert.equal(lines[rowAt(text, site.at) - 1], 4)
    }
  }
}

function checkVectorPopFallback(read, style) {
  const fixture = `// Count the empty stack separately 🍃
choose(items Vec<uint>,fallback uint) uint:
 value=items.pop() ?? fallback
 value
local() uint:
 queue=Vec<uint>{}
 queue.pop() ?? 43
grouped(items Vec<uint>) uint:
 (items.pop() ?? 5) * 10
flags(lambda Vec<bool>) bool:
 lambda.pop() ?? true
struct OwnStack: value ?uint
OwnStack.pop() ?uint: value
custom(stack OwnStack) uint:
 stack.pop() ?? 59
indexed(stacks Vec<uint>[2],i uint) uint:
 stacks[i].pop() ?? 61
nested(items Vec<?uint>, fallback ?uint) ?uint:
 items.pop() ?? fallback
multiline(items Vec<uint>,fallback uint) uint:
 items.pop() ?? (
  fallback
 )
`
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { text, lines, sites, mixed, paused } = read(source, style)
    assert.ok(!mixed && !paused, text)
    assert.equal(lines.length, text.split('\n').length)
    if (style === 1) {
      assert.match(text, /value = items\.pop\(\) if items else fallback/)
      assert.match(text, /return queue\.pop\(\) if queue else 43/)
      assert.match(text, /return \(items\.pop\(\) if items else 5\) \* 10/)
      assert.match(text, /return lambda_\.pop\(\) if lambda_ else True/)
      assert.match(text, /or_else\(stack\.pop\(\), lambda: 59\)/)
      assert.match(text, /or_else\(stacks\[i\]\.pop\(\), lambda: 61\)/)
      assert.equal((text.match(/or_else\(items\.pop\(\), lambda: fallback\)/g) || []).length, 2, text)
    }
    for (const token of ['value=items', 'items.pop() ??', 'pop() ?? fallback', 'fallback' + eol + ' value', 'queue.pop()']) {
      const start = source.indexOf(token)
      const hits = sites.filter(site => site.start === start)
      if (style === 3 && token === 'value=items') assert.ok(hits.length, token)
      else assert.equal(hits.length, 1, token)
      for (const hit of hits) assert.equal(lines[rowAt(text, hit.at) - 1], rowAt(source, start), token)
    }
  }
  for (const [directive, type] of [
    ['import std/vec as vectors', 'vectors.Vec'],
    ['import std/vec: Vec', 'Vec'],
    ['import std/vec.*', 'Vec'],
    ['import custom: Vec', 'Vec'],
  ]) {
    const ambiguous = read(`${directive}\nread(items ${type}<uint>) uint: items.pop() ?? 23\n`, style)
    assert.ok(!ambiguous.mixed && !ambiguous.paused, ambiguous.text)
    if (style === 1) assert.match(ambiguous.text, /or_else\(items\.pop\(\), lambda: 23\)/)
  }
}

function checkNamedValueScope(read, style) {
  const input = `// A value expression keeps the outer binding 🪴
select_value(value uint,input ?uint) uint:
 return if value=input: value else: value
select_flag(flag bool,input ?bool) bool:
 return if flag=input: flag else: flag
fresh(input ?uint) uint:
 return if selected=input: selected else: 7
struct Box: amount uint
Box.choose(input ?uint) uint:
 return if self=input: self+amount+3 else: self.amount
multiline(input ?uint,old uint) uint:
 return (if old=input: // Keep the condition comment
  old+3 // Keep the selected comment
 else:
  old+7 // Keep the fallback comment
 )
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = input.replaceAll('\n', eol)
    const { text, lines, sites, paused, mixed } = read(source, style)
    assert.ok(!paused && mixed, text)
    assert.equal(lines.length, text.split('\n').length)
    const body = text.slice(0, text.indexOf('struct Box') < 0 ? text.indexOf('Box') : text.indexOf('struct Box'))
    assert.doesNotMatch(body, /qq \| /)
    const valuePattern = [
      /lambda (qq_opt\d+): \(lambda value: value\)\(\1\) if \1 is not None else value/,
      /const (qq_opt\d+) = input; if \(\1 !== null\) \{ const value = \1; return value \} return value/,
      /func\(\) uint \{ (qq_opt\d+) := input; if \1 != nil \{ value := \*\1; _ = value; return value \}; return value/,
    ]
    assert.match(text, valuePattern[style - 1])
    if (style === 1) assert.match(text, /lambda self, (qq_self\d+): self \+ \1.amount \+ 3[\s\S]*else self.amount/)
    if (style === 2) assert.match(text, /return self \+ this.amount \+ 3 \} return this.amount/)
    if (style === 3) assert.match(text, /qq \| Box.choose\(input \?uint\)/)
    for (const mark of ['Keep the condition comment', 'Keep the selected comment', 'Keep the fallback comment']) {
      assert.match(text, new RegExp(`qq \\| .*${mark}`))
      assert.equal(lines[row(text, text.indexOf(mark)) - 1], row(source, source.indexOf(mark)))
    }
    for (const site of sites) assert.equal(lines[row(text, site.at) - 1], row(source, site.start), site.value)
    const expression = source.indexOf('if value=input')
    for (const offset of [3, 9, 16, 28]) {
      const hits = sites.filter(site => site.start === expression + offset)
      assert.equal(hits.length, 1, text)
    }
    assert.ok(sites.every(site => !/^qq_(?:opt|self)\d/.test(site.value)), text)
  }
  const cases = [
    ['guard(input ?uint) uint: return if __debug__=input: __debug__ else: 7'],
    ['guard(input ?uint) uint: return if Math=input: (Math+4)/2 else: 7'],
    [
      'guard(nil uint,input ?uint) uint: return if chosen=input: chosen else: nil',
      'guard(input ?uint) uint: return (if chosen=input: chosen else: 7)+1',
    ],
  ][style - 1]
  cases.push(`struct Pair: left,right uint
build(input ?uint) uint:
 return (if Pair=input: Pair{Pair,10} else: Pair{20,30}).left
`)
  for (const source of cases) {
    const result = read(source, style)
    assert.ok(!result.paused && result.mixed, result.text)
    const start = source.indexOf('=input')
    assert.ok(result.sites.some(site => site.start === start + 1 && site.value === 'input'), result.text)
  }
}

module.exports = function checkOptionals(read, style) {
  checkVectorPopFallback(read, style)
  require('./optional-tuple.test')(read, style)
  if (style === 3) checkSdkOptions(read)
  for (const [imports, parse, args] of [
    ['', 'html.parse', '&pos'],
    ['import std/html as h\n', 'h.parse', '&pos,none']
  ]) {
    const source = `${imports}links(s str) uint uses alloc:
 page=${parse}(s)
 pos=0
 while page.next(${args}) as tag:
  href=tag.attr("href") else continue
  return href.len
 0
`
    const { text, mixed, paused, sites, lines } = read(source, style)
    assert.ok(!paused && !mixed, text)
    const at = source.indexOf('tag:')
    const names = sites.filter(site => site.start === at)
    if (style === 1) {
      assert.equal(names.length, 1)
      assert.equal(names[0].value, text.slice(0, text.indexOf('.attr(')).match(/\w+$/)[0])
    } else {
      assert.deepEqual(names.map(site => site.value), ['tag', 'tag'])
      assert.notEqual(names[0].at, names[1].at)
    }
    for (const site of names) assert.equal(lines[rowAt(text, site.at) - 1], rowAt(source, at))
    assert.equal(text.split('.next(').length, 2, text)
    assert.equal(text.split('.attr(').length, 2, text)
    const tail = source.replace('  return href.len\n 0', '  _=href.len').replace(' uint uses', ' uses')
    const loop = read(tail, style)
    assert.ok(!loop.paused && !loop.mixed, loop.text)
    const hits = loop.sites.filter(site => site.start === tail.indexOf('tag:'))
    assert.deepEqual(hits.map(site => site.value), style === 1 ? ['tag'] : ['tag', 'tag'])
    assert.equal(new Set(hits.map(site => site.at)).size, hits.length)
    assert.equal(loop.sites.filter(site => site.start === tail.indexOf('tag.attr') && site.value === 'tag').length, 1)
    const split = tail.replace(args, '\n  ' + args + ',\n ')
    const continued = read(split, style)
    assert.ok(!continued.mixed && !continued.paused, continued.text)
    const binder = split.indexOf('tag:')
    const links = continued.sites.filter(site => site.start === binder)
    assert.equal(links.length, 1, continued.text)
    assert.equal(continued.lines[rowAt(continued.text, links[0].at) - 1], rowAt(split, binder))
    assert.equal(continued.text.split('.next(').length, 2, continued.text)
    if (style !== 3) {
      const helper = read(tail.replaceAll('tag', 'ref'), style)
      assert.ok(!helper.mixed && !helper.paused, helper.text)
      assert.match(helper.text, /qq_option\d+ :?= page.next\(ref\(pos\)/)
    }
    if (style === 3) assert.match(text,
      /(qq_value\d+) := tag\.attr\("href"\)\s+if \1 == nil \{\s+continue\s+\}\s+href := \*\1/)
  }
  checkGuardPayload(read, style)
  checkWhilePayload(read, style)
  checkNamedValueScope(read, style)
  const source = `pick(x ?uint) ?uint: x
fallback() uint: 7
choose(previous uint, value ?uint) uint:
 previous=pick(value) else return previous
 previous
reuse(previous uint, value ?uint) uint:
 previous=value else { previous+1 }
 previous
once(value ?uint) uint:
 x=pick(value) ?? fallback()
 x
nested(a,b ?uint, flag bool) uint:
 if flag: a ?? (b ?? 4) else: 6
last(value ?bool) bool: value ?? true
update(i *uint,x ?uint) ?uint { *i=1; x }
saved(input ?uint) uint:
 data=[2,3]
 i=0
 data[i]=update(&i,input) else { i+=1; data[0]+i }
 data[0]
checked(ok bool) ?uint!bad:
 if !ok: fail bad
 none
recover(ok bool) uint:
 x=(checked(ok) !bad: return 9) ?? fallback()
 x
`
  const view = read(source, style)
  const { text, lines, sites } = view
  const guarded = /(qq_value\d+) :?= pick\(value\)\s+if \(?\1 (?:is None:|=== null\) \{|== nil \{)\s+return previous\s+\}?\s*previous = (\*?)\1\b/.exec(text)
  assert.ok(guarded && !view.mixed && !view.paused, text)
  assert.equal(guarded[2], style === 3 ? '*' : '')
  const clash = read(source.replaceAll('previous', guarded[1]), style)
  assert.ok(clash.text.includes(guarded[1] + ' = ' + guarded[2] + guarded[1] + '_'), clash.text)
  assert.match(text, [
    /previous = value if value is not None else previous \+ 1/,
    /previous = value \?\? previous \+ 1/,
    /if (qq_value\d+) == nil \{\s+previous = previous \+ 1\s+\} else \{\s+previous = \*\1/
  ][style - 1])
  assert.match(text, [
    /x = pick\(value\)\s+if x is None:\s+x = fallback\(\)/,
    /const x = pick\(value\) \?\? fallback\(\)/,
    /var x uint\s+if (qq_value\d+) := pick\(value\); \1 != nil \{\s+x = \*\1\s+\} else \{\s+x = fallback\(\)/
  ][style - 1])
  if (style === 1) {
    assert.match(text, /return \(a if a is not None else b if b is not None else 4\) if flag else 6/)
    assert.match(text, /return value if value is not None else True/)
  }
  if (style === 3) {
    assert.match(text, /orElse\(a, func\(\) uint \{ return orElse\(b, func\(\) uint \{ return 4/)
    assert.match(text, /orElse\(value, func\(\) bool \{ return true/)
    assert.match(text, /var x uint\s+if (qq_value\d+) := result\d+; \1 != nil/)
    const scoped = read(`get(n uint) uint: n+1
pick(n uint) ?uint: n
step(x uint) uint:
 get=pick(get(x)) ?? 9
 get
small(n byte) byte: n
widen(v ?uint,n byte) uint: v ?? small(n)
`, style)
    assert.ok(!scoped.mixed && !scoped.paused, scoped.text)
    assert.match(scoped.text, /get := orElse\(pick\(get\(x\)\), func\(\) uint \{ return 9/)
    assert.match(scoped.text, /func\(\) uint \{ return uint\(small\(n\)\)/)
    const lookup = read('at(xs []byte) byte:\n x=xs?[1] ?? 42\n x\n', style)
    assert.match(lookup.text, /var x byte\s+if (qq_value\d+) := get_optional\(xs, 1\); \1 != nil \{\s+x = \*\1/)
  }
  assert.match(text, /(qq_slot\d+) :?= (?:ref\(|&)data\[i\]\)?\s+(?:const )?(qq_value\d+) :?= update\([\s\S]*?\*?\1(?:\[0\])? = data\[0\] \+ i[\s\S]*?\*?\1(?:\[0\])? = \2/)
  assert.match(text, /checked\(ok\)[\s\S]*?bad[\s\S]*?return 9[\s\S]*?fallback\(\)/)
  assert.equal((text.match(/checked\(ok\)/g) || []).length, 1)
  assert.equal(lines.length, text.split('\n').length)
  assert.ok(!sites.some(s => /^qq_(?:value|slot)\d/.test(s.value)))
  for (const token of ['pick(value)', 'data[i]', 'update(&i', 'checked(ok)', 'fallback()\n x']) {
    const site = sites.find(s => s.symbol && s.start === source.indexOf(token))
    assert.ok(site, token)
    assert.equal(lines[text.slice(0, site.at).split('\n').length - 1], source.slice(0, site.start).split('\n').length)
  }

  // The success path unwraps exactly one layer, even for a present zero.
  const exits = `get(n ?uint) uint: n ?? { return 7 }
take(n ?uint) uint: return n else return 5
nested(n ? ?uint) ?uint: n ?? { return none }
promote(n ?uint) ?uint: n ?? { return none }
pair(p ?(uint,uint)) (uint,uint): p else return (5,6)
stop(n ?uint) uint!bad: n ?? { fail bad }
`
  const ret = read(exits, style)
  assert.ok(!ret.paused, ret.text)
  assert.equal(ret.mixed, style !== 3, ret.text)
  if (style !== 3) {
    assert.match(ret.text, /qq \| nested\(n \? \?uint\) \?uint: n \?\? \{ return none \}/)
  } else {
    assert.equal((ret.text.match(/return \*result\d+/g) || []).length, 4, ret.text)
    assert.match(ret.text, /return (result\d+)\.First, \1\.Second/)
    assert.match(ret.text, /return \*result\d+, nil/)
    assert.match(ret.text, /func promote\([^{}]+\{[^{}]+\{[^{}]+\}\s+return result\d+\s*\}/)
  }
  for (const { index } of exits.matchAll(/(?:n|p) (?:\?\?|else)/g)) {
    const sites = ret.sites.filter(s => s.start === index)
    assert.equal(sites.length, 1, ret.text)
    const row = ret.text.slice(0, sites[0].at).split('\n').length - 1
    assert.equal(ret.lines[row], exits.slice(0, index).split('\n').length)
  }
  checkOptionalDepth(read, style)
}

function checkOptionalDepth(read, style) {
  if (style === 3) return
  const fixture = `// The checked index distinguishes a stored none from a missing element 🧺
read_slot(slots const []?uint,idx uint) uint:
 payload=slots?[idx] ?? 7
 payload ?? 13
choose(input ? ?uint) uint:
 payload=input ?? 7
 payload ?? 13
plain(input ?bool) bool: input ?? true
`
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const view = read(source, style)
    assert.ok(!view.paused && view.mixed, view.text)
    assert.deepEqual(view, read(source, style))
    const prefix = style === 1 ? '# qq | ' : '// qq | '
    const projected = view.text.split('\n')
    for (const [i, line] of fixture.split('\n').slice(1, 7).entries()) {
      assert.ok(projected.some((text, index) => text === prefix + line && view.lines[index] === i + 2), line)
    }
    const plain = style === 1 ? 'return input if input is not None else True' : 'return input ?? true'
    assert.ok(view.text.includes(plain), view.text)
    for (const token of ['slots?[', 'idx]', 'input ?? 7', '13\n']) {
      const start = source.indexOf(token.replace('\n', eol))
      assert.ok(start >= 0, token)
      const hits = view.sites.filter(site => site.start === start)
      assert.equal(hits.length, 1, token)
      assert.equal(view.lines[row(view.text, hits[0].at) - 1], row(source, start), token)
    }
  }
}
