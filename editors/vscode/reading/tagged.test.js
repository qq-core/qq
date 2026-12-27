const assert = require('node:assert/strict')

function checkFirstBranchRow(source, view) {
  const start = source.indexOf('.Empty: break') + 1
  const hits = view.sites.filter(site => site.start === start)
  assert.equal(hits.length, 1, view.text)
  const row = view.text.slice(0, hits[0].at).split('\n').length - 1
  assert.equal(view.lines[row], source.slice(0, start).split('\n').length, 'first tagged match arm')
}

function checkReorderedPatterns(read, style) {
  for (const pattern of ['.Alpha(left,right) | Message.Beta(_,right,left)',
    'Message . Alpha(left,right) | .Beta(_,right,left)']) {
    const input = `// Reordered payload slots 🏷
enum Message: Alpha(a uint,b uint), Beta(ignored byte,b uint,a uint), End
score(value Message) uint:
 match value:
  ${pattern}:
   left*100+right
  .End: 0
`
    for (const eol of ['\n', '\r\n']) {
      const source = input.replaceAll('\n', eol)
      const view = read(source, style)
      assert.ok(!view.mixed && !view.paused, view.text)
      const start = source.indexOf(pattern)
      const row = source.slice(0, start).split('\n').length
      for (const token of pattern.matchAll(/\b(?:Message|Alpha|Beta|left|right)\b/g)) {
        const hits = view.sites.filter(site => site.start === start + token.index)
        assert.deepEqual(hits.map(site => site.value), [token[0]], view.text)
        const at = view.text.slice(0, hits[0].at).split('\n').length - 1
        assert.equal(view.lines[at], row)
        const binder = token[0] === 'left' || token[0] === 'right'
        if (!binder || style === 1) assert.match(view.text.split('\n')[at], /\bcase\b/)
        else if (token.index < pattern.indexOf('|')) assert.match(view.text.split('\n')[at], /\b(?:let|var)\b/)
      }
    }
  }
}

module.exports = function checkTagged(read, style) {
  checkReorderedPatterns(read, style)
  const once = `enum Direction:
 North
 South
const LIMIT=3
struct Point: value uint
_pick(ok bool) Point!missing:
 if !ok: fail missing
 Point{1}
_label(code uint) uint:
 match code:
  LIMIT: 1
  _: 2
`
  const links = read(once, style)
  assert.ok(!links.mixed && !links.paused, links.text)
  // Repeated types and guard expressions should leave the original link intact.
  for (const token of ['Direction', 'Point!missing', 'code:\n']) {
    const start = once.indexOf(token)
    const sites = links.sites.filter(s => s.start === start)
    assert.equal(sites.length, 1, token)
    const row = links.text.slice(0, sites[0].at).split('\n').length - 1
    assert.equal(links.lines[row], once.slice(0, start).split('\n').length)
  }

  if (style === 1) {
    const row = (text, offset) => text.slice(0, offset).split('\n').length
    const ordered = `// Tagged match order 🏷
enum Choice: Number(uint), Empty
_once(value Choice) Choice: value
early(value Choice) uint:
 match _once(value):
  _: 8
  .Number(n): n+2
  .Empty: 0
middle(value Choice) uint:
 match value:
  .Number(n): n+2
  _: 8
  .Empty: 0
final_default(value Choice) uint:
 match value:
  .Number(n): n+2
  _: 8
`
    for (const eol of ['\n', '\r\n']) {
      const input = ordered.replaceAll('\n', eol)
      const view = read(input, style)
      assert.ok(!view.mixed && !view.paused, view.text)
      const lines = view.text.split('\n')
      const cases = name => view.text.split(`def ${name}(`)[1].split('\ndef ')[0]
        .split('\n').map(line => line.trim()).filter(line => line.startsWith('case '))
      assert.deepEqual(cases('early'), ['case _ if True:', 'case Choice.Number(n):', 'case Choice.Empty:'])
      assert.deepEqual(cases('middle'), ['case Choice.Number(n):', 'case _ if True:', 'case Choice.Empty:'])
      assert.deepEqual(cases('final_default'), ['case Choice.Number(n):', 'case _:'])
      assert.equal(view.text.match(/_once\(value\)/g)?.length, 1, view.text)
      const wildcards = [...input.matchAll(/^  _:/gm)].map(token => row(input, token.index))
      assert.deepEqual(lines.flatMap((line, i) => /^\s*case _(?: if True)?:$/.test(line) ? [view.lines[i]] : []), wildcards)
      const tokens = /(?<=\bmatch )(?:value|_once)\b|(?<=\.)(?:Number|Empty)\b|(?<=\.Number\()\w+(?=\))/g
      for (const token of input.matchAll(tokens)) {
        const hits = view.sites.filter(site => site.start === token.index)
        assert.deepEqual(hits.map(site => site.value), [token[0]], view.text)
        assert.equal(view.lines[row(view.text, hits[0].at) - 1], row(input, token.index), token[0])
      }
      for (const pattern of ['_ | .Empty', '.Empty | _']) {
        const mixed = `enum Choice: Number(uint), Empty
mixed(value Choice) uint:
 match value:
  ${pattern}: 8
  .Number(n): n+2
`.replaceAll('\n', eol)
        const fallback = read(mixed, style)
        assert.ok(fallback.mixed && !fallback.paused, fallback.text)
        const authored = mixed.trimEnd().split(eol).slice(1)
        const shown = fallback.text.split('\n')
        const at = shown.indexOf(`# qq | ${authored[0]}`)
        assert.deepEqual(shown.slice(at, at + authored.length), authored.map(line => `# qq | ${line}`))
        assert.deepEqual(fallback.lines.slice(at, at + authored.length), authored.map((_, i) => i + 2))
      }
    }

    const fixture = `import opcodes as class
enum Frame: Idle, Data(uint)
score(frame Frame) uint:
 match frame:
  Frame . Data(n): n
  Frame.Idle: 0
// Code from the wire 🍃
priority(code uint) uint:
 match code:
  class . yield: 9
  _: 0
`
    for (const eol of ['\n', '\r\n']) {
      const input = fixture.replaceAll('\n', eol)
      const view = read(input, style)
      assert.ok(!view.paused && !view.mixed, view.text)
      for (const [authored, rendered, words] of [
        ['Frame . Data', 'Frame.Data(n):', ['Frame', 'Data']],
        ['Frame.Idle', 'Frame.Idle:', ['Frame', 'Idle']],
        ['class . yield', 'class_.yield_:', ['class', 'yield']],
      ]) {
        const line = view.text.indexOf(`case ${rendered}`)
        assert.ok(line >= 0, view.text)
        for (const word of words) {
          const start = input.indexOf(authored) + authored.indexOf(word)
          const hits = view.sites.filter(site => site.start === start)
          assert.equal(hits.length, 1, word)
          assert.equal(hits[0].at, line + 'case '.length + rendered.indexOf(word), word)
          assert.equal(hits[0].value, word)
          assert.equal(view.lines[row(view.text, hits[0].at) - 1], row(input, start), word)
        }
      }
    }
  }

  if (style === 2) {
    const ordered = `// Tagged match order 🏷
enum Choice: Number(uint), Empty
_once(value Choice) Choice: value
early(value Choice) uint:
 match _once(value):
  _: 8
  .Number(n): n+2
  .Empty: 0
middle(value Choice) uint:
 match value:
  .Number(n): n+2
  _: 8
  .Empty: 0
final_default(value Choice) uint:
 match value:
  .Number(n): n+2
  _: 8
early_break(value Choice) uint:
 total uint=0
 for _..2:
  match value:
   _: break
   .Number(value): total+=value
   .Empty: total+=1
 total
scoped_break(value Choice) uint:
 total uint=0
 for _..2:
  match value:
   .Number(value):
    total+=value
    break
   _: total+=1
 total
`
    for (const eol of ['\n', '\r\n']) {
      const source = ordered.replaceAll('\n', eol)
      const view = read(source, style)
      assert.ok(!view.mixed && !view.paused, view.text)
      const block = name => view.text.split(`function ${name}(`)[1].split('\nfunction ')[0]
      const early = block('early')
      assert.match(early, /const (\w+) = _once\(value\)\s+if \(true\) \{\s+return 8/)
      const subject = early.match(/const (\w+) = _once/)[1]
      assert.ok(early.includes(`} else if (${subject}.tag === Choice.Number)`), early)
      assert.equal(early.match(/_once\(value\)/g)?.length, 1, view.text)
      assert.match(block('middle'), /if \(\w+\.tag === Choice\.Number\)[\s\S]+\} else if \(true\) \{\s+return 8/)
      assert.match(block('final_default'), /switch \(value\.tag\)[\s\S]+default: \{\s+return 8/)
      assert.match(block('early_break'), /if \(true\) \{\s+break\s+\} else if \(\w+\.tag === Choice\.Number\)/)
      const scoped = block('scoped_break')
      assert.match(scoped, /if \((\w+)\.tag === Choice\.Number\) \{\s+let \[value\] = \1\.payload/)
      assert.match(scoped, /break\s+\} else/)
      const tokens = /(?<=\bmatch )(?:value|_once)\b|(?<=\.)(?:Number|Empty)\b|(?<=\.Number\()\w+(?=\))/g
      for (const token of source.matchAll(tokens)) {
        const hits = view.sites.filter(site => site.start === token.index)
        assert.deepEqual(hits.map(site => site.value), [token[0]], view.text)
        const at = view.text.slice(0, hits[0].at).split('\n').length - 1
        assert.equal(view.lines[at], source.slice(0, token.index).split('\n').length, token[0])
      }
    }
  }

  if (style === 3) {
    const ordered = `// Select the first matching arm 🏷
enum Ordered: Number(uint), Empty
pick(value Ordered) uint:
 match value:
  _: 8
  .Number(n): n+2
  .Empty: 0
`
    const repeated = `enum Repeated: Number(uint), Empty
pick(value Repeated) uint:
 match value:
  .Number(n): n+1
  Repeated.Number(m): m+2
  .Empty: 0
`
    const repeatedAlternative = `enum Alternative: Number(uint), Empty
pick(value Alternative) uint:
 match value:
  .Number(n) | .Number(n): n+1
  .Empty: 0
`
    const variants = Array.from({ length: 9 }, (_, n) => `Tag${n}`)
    const large = `enum Large: ${variants.map(name => `${name}(uint)`).join(', ')}
pick(value Large) uint:
 match value:
${variants.map((name, n) => `  .${name}(value): value+${n}`).join('\n')}
`
    const distinct = read(large, style)
    assert.ok(!distinct.mixed && !distinct.paused, distinct.text)
    assert.match(distinct.text, /case Large_Tag8:/)
    const rowAt = (text, at) => text.slice(0, at).split('\n').length
    for (const source of [ordered, repeated, repeatedAlternative, large + '  .Tag0(value): value+9\n']) {
      for (const eol of ['\n', '\r\n']) {
        const input = source.replaceAll('\n', eol)
        const view = read(input, style)
        assert.ok(view.mixed && !view.paused, view.text)
        assert.doesNotMatch(view.text, /switch/)
        const start = input.indexOf('pick(')
        const authored = input.slice(start).trimEnd().split(eol)
        const first = rowAt(input, start)
        const lines = view.text.split('\n')
        const at = lines.indexOf('// qq | ' + authored[0])
        assert.deepEqual(lines.slice(at, at + authored.length), authored.map(line => '// qq | ' + line))
        assert.deepEqual(view.lines.slice(at, at + authored.length), authored.map((_, n) => first + n))
        for (const token of input.slice(start).matchAll(/\b(?:Number|Tag\d+)\b|(?<=  )_/g)) {
          const from = start + token.index
          const matches = view.sites.filter(site => site.start === from)
          assert.equal(matches.length, 1, token[0])
          assert.equal(matches[0].value, token[0])
          assert.equal(view.lines[rowAt(view.text, matches[0].at) - 1], rowAt(input, from))
        }
      }
    }
    const repeatedLoop = `enum Loop: Number(uint), Empty
pick(value Loop) uint:
 total uint=0
 for _..2:
  match value:

   .Number(n):
    total+=n
    break
   .Number(m): total+=m+100
   _: total+=1
 total
`
    for (const eol of ['\n', '\r\n']) {
      const input = repeatedLoop.replaceAll('\n', eol)
      const view = read(input, style)
      assert.ok(!view.mixed && !view.paused, view.text)
      assert.match(view.text, /if (\w+)\.tag == Loop_Number \{[\s\S]*break\s+\} else if \1\.tag == Loop_Number/)
      for (const token of input.matchAll(/(?<=\.)Number/g)) {
        const hits = view.sites.filter(site => site.start === token.index)
        assert.equal(hits.length, 1, view.text)
        assert.equal(view.lines[rowAt(view.text, hits[0].at) - 1], rowAt(input, token.index))
      }
    }
  }

  const source = `enum Packet: Empty, Text(str), Point(uint,uint), Moved(byte,uint,uint)
_get(input Packet) Packet: input
_read(input Packet) uint:
 match _get(input):
  .Text(text): text.len
  .Point(x,y) | Packet.Moved(_,y,x): x*100+y
  .Empty: 0
_consume(item Packet) uint:
 match item:
  .Text(item): item.len
  .Point(_,y): y
  .Moved(_,_,y): y
  _: 0
_until(items const []Packet) uint:
 total=0
 for item in items:
  match item:
   .Empty: break
   .Point(x,_): total+=x
   _: continue
 total
_flags(item Packet) bool:
 match item:
  .Empty: true
  _: false
`
  const limits = `enum Code: Stop, Next
step(i uint) uint: i
run(stop uint) uint:
 total=0
 for i..5:
  match step(i):
   0 | 1:
    if i==stop: break
   2: continue
   _: total+=1
 total
early(stop Code) uint:
 total=0
 for _..4:
  match stop:
   .Stop: break
   .Next: total+=1
 total
`
  const result = read(limits, style)
  assert.ok(!result.mixed && !result.paused, result.text)
  assert.equal(result.text.match(/step\(i\)/g)?.length, 1)
  if (style === 1) assert.match(result.text, /match step\(i\):\s+case 0 \| 1:/)
  else {
    assert.doesNotMatch(result.text, /switch/)
    assert.match(result.text, /if \(?(qq_match\d+) ===? 0 \|\| \1 ===? 1/)
    assert.match(result.text, /if \(?qq_match\d+ ===? Code[._]Stop\)? \{\s+break/)
  }
  for (const term of ['step(i):', 'stop: break', 'total+=1', 'early(stop Code)']) {
    const start = limits.indexOf(term)
    const site = result.sites.find(s => s.start === start)
    assert.ok(site, term)
    const row = result.text.slice(0, site.at).split('\n').length - 1
    assert.equal(result.lines[row], limits.slice(0, start).split('\n').length, term)
  }

  const exchange = read(`enum Item: One(uint), Two(uint)
_exchange() uint:
 a=Item.One(1)
 b=Item.Two(2)
 a=b
 b=a
 x=match a:
  .One(x): x+1
  _: 0
 x
`, style)
  assert.ok(!exchange.paused && !exchange.mixed, exchange.text)
  if (style !== 1) assert.match(exchange.text, /(qq_result\d+) = x \+ 1[\s\S]*x = \1\s+return x/)
  const view = read(source, style)
  const { text, lines, sites } = view
  assert.ok(!view.paused && !view.mixed, text)
  assert.equal(text.match(/_get\(input\)/g)?.length, 1)
  assert.equal(text.split('\n').length, lines.length)
  checkFirstBranchRow(source, view)
  const crlf = source.replaceAll('\n', '\r\n')
  checkFirstBranchRow(crlf, read(crlf, style))
  for (const match of source.matchAll(/match (item):/g)) {
    const start = match.index + 6
    const hits = sites.filter(s => s.start === start)
    assert.equal(hits.length, 1, text)
    const row = text.slice(0, hits[0].at).split('\n').length - 1
    assert.equal(lines[row], source.slice(0, start).split('\n').length)
  }
  const token = sites.find(s => s.start === source.indexOf('text)'))
  assert.equal(token?.value, 'text')
  assert.equal(lines[text.slice(0, token.at).split('\n').length - 1], 5)
  if (style === 1) {
    assert.match(text, /match _get\(input\):\s+case Packet\.Text\(text\):/)
    return
  }
  const js = style === 2
  assert.doesNotMatch(text, /case Packet[._]\w+\(/)
  assert.match(text, js ? /switch \((qq_match\d+)\.tag\) \{\s+case Packet\.Text: \{\s+let \[text\] = \1\.payload/ : /switch (qq_match\d+)\.tag \{\s+case Packet_Text:\s+text := \1\.payload\[0\]/)
  assert.match(text, js ? /\[, y, x\] = qq_match\d+\.payload/ : /y, x = (qq_match\d+)\.payload\[1\], \1\.payload\[2\]/)
  assert.match(text, js ? /let \[item\] = qq_match\d+\.payload/ : /item := qq_match\d+\.payload\[0\]/)
  assert.match(text, js ? /const (qq_match\d+) = item\s+if \(\1\.tag === Packet\.Empty\) \{\s+break/ : /(qq_match\d+) := item\s+if \1\.tag == Packet_Empty \{\s+break/)
  assert.match(text, js ? /switch \(item\.tag\) \{\s+case Packet\.Empty:/ : /switch item\.tag \{\s+case Packet_Empty:/)
  for (const name of ['Packet', 'Moved']) {
    const start = source.indexOf(name, source.indexOf('|'))
    assert.ok(sites.some(s => s.start === start && s.value === name))
  }
}
