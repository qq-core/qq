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
    for (const value of ['variable', 'mixed', 'parameter', 'local']) {
      assert.ok(view.text.includes('range [...]auto{"' + value + '"'), view.text)
    }
    assert.match(view.text, /range \[\.\.\.\]auto\{fmt\.Sprintf\(/)
    const mark = sites.find(site => site.sourceValue === '"\\xef\\xbb\\xbf"')
    assert.equal(mark?.value, '"\\ufeff"')
    assert.ok(view.text.includes('range [...]string{' + mark.value + '}'), view.text)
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

function checkSdkIteration(read) {
  const buffers = read(`import std/fs as disk
import std/io: read_stdin
each(path str) uint!open|read uses io alloc:
 use a=disk.read_all(path)?
 use b=read_stdin()?
 n=0
 for x in a.as_str(): n+=x as uint
 for y in b.as_str(): n+=y as uint
 n
`, 3)
  assert.ok(!buffers.paused && !buffers.mixed, buffers.text)
  for (const name of ['a', 'b']) {
    assert.ok(buffers.text.includes('range []byte(' + name + '.as_str()) {'), buffers.text)
  }
  const bytes = read(`const LABEL="abc"
copy(s str) str: s
scan(s str,data const []byte,p const *str) uint:
 total=0
 for a in s[1..]: total+=a as uint
 for b in s[..][..2]: total+=b as uint
 for c in copy(s)[..]: total+=c as uint
 for d in data[1..]: total+=d as uint
 for e in LABEL: total+=e as uint
 part="é"[..]
 alias=part
 for f in alias: total+=f as uint
 window=(*p)[..]
 for g in window: total+=g as uint
 total
`, 3)
  assert.ok(!bytes.mixed && !bytes.paused, bytes.text)
  for (const value of ['s[1:]', 's[:][:2]', 'copy(s)[:]', 'LABEL', 'alias', 'window']) {
    assert.ok(bytes.text.includes('range []byte(' + value + ')'), bytes.text)
  }
  assert.ok(bytes.text.includes('range data[1:]'), bytes.text)
  const result = read(`import std/str as text
import std/url
import std/owned_map as om
import std/path: base
import std/fs
import std/http as h
sum_bytes(reader *h.ReqReader) uint!net|badhttp|limit|eof|wouldblock|timeout uses alloc io net:
 req=reader.try_read()?
 n=0
 for b in req.body(): n+=b as uint
 n
struct Plain: data const []byte
Plain.as_str() const []byte: data
Plain.get(i uint) const []byte: data[i..]
sdk_text(s str,lines *fs.Lines,p Plain) uint:
 leaf=base(text.trim(s))
 n=0
 for b in leaf: n+=b as uint
 for b in base(s): n+=b as uint
 for b in lines.get(0): n+=b as uint
 for b in p.get(0): n+=b as uint
 n
struct Logger: buf text.Buf
pair(s str,raw const []byte) (str,const []byte)!empty:
 if s.len==0: fail empty
 (s,raw)
fallback(s str,raw const []byte) uint:
 key,vals=pair(s,raw) catch { empty: ("",raw) }
 n=0
 for b in key: n+=b as uint
 for b in vals: n+=b as uint
 n
early(s str) uint:
 _,suffix=url.parse_target(s) catch { badurl: return 0 }
 n=0
 for b in suffix: n+=b as uint
 n
weight(pair Fn() (uint,str),read fn() str) uint:
 _,piece=pair()
 n=0
 for b in piece: n+=b as uint
 for c in read(): n+=c as uint
 n
key_size(it *om.Iter<uint>) uint!missing:
 token,_=it.next() else missing
 n=0
 for b in token: n+=b as uint
 n
tail_size(s str) uint!badurl:
 _,tail=url.parse_target(s)?
 n=0
 for b in tail: n+=b as uint
 n
mixed(s str,b const []byte) (str,const []byte): (s,b)
sizes(s str,b const []byte) uint!missing:
 label,body=(s,b)
 pick,rest=if s.len>0: mixed(s,b) else: mixed("",b)
 left,right=text.rsplit_once(s," ") else missing
 part,data=mixed(s,b)
 n=0
 for a in label: n+=a as uint
 for b1 in body: n+=b1 as uint
 for c in pick: n+=c as uint
 for d in rest: n+=d as uint
 for x in left: n+=x as uint
 for y in right: n+=y as uint
 for z in part: n+=z as uint
 for w in data: n+=w as uint
 n
len(log const *Logger,plain Plain) uint uses alloc:
 parts=log.buf.as_str()
 use copy=text.buf_from(parts)
 bytes=plain.as_str()
 window=log.buf.as_str()[..]
 raw=plain.as_str()[..]
 count=0
 for a in parts: count+=a as uint
 for b in log.buf.as_str()[..]: count+=b as uint
 for c in bytes: count+=c as uint
 for d in plain.as_str(): count+=d as uint
 for e in copy.as_str(): count+=e as uint
 for f in text.buf_from(parts).as_str(): count+=f as uint
 for g in window: count+=g as uint
 for h in raw: count+=h as uint
 count
`, 3)
  assert.ok(!result.mixed && !result.paused, result.text)
  for (const value of ['[]byte(parts)', '[]byte(log.buf.as_str()[:])', 'bytes', 'plain.as_str()',
                       '[]byte(copy.as_str())', '[]byte(text.buf_from(parts).as_str())', '[]byte(window)', 'raw',
                       '[]byte(left)', '[]byte(right)', '[]byte(part)', 'data', '[]byte(tail)',
                       '[]byte(key)', 'vals', '[]byte(suffix)', '[]byte(label)', 'body', '[]byte(pick)', 'rest',
                       '[]byte(token)', '[]byte(piece)', '[]byte(read())',
                       '[]byte(req.body())', '[]byte(leaf)', '[]byte(base(s))', '[]byte(lines.get(0))', 'p.get(0)']) {
    assert.ok(result.text.includes('range ' + value + ' {'), result.text)
  }
  const take = read(`struct Buf: data str
Buf.take() (uint,str): (data.len,data)
read(b Buf) uint:
 _,tail=b.take()
 n=0
 for c in tail: n+=c as uint
 n
`, 3)
  assert.ok(!take.mixed && take.text.includes('range []byte(tail) {'), take.text)
  const scan = `import std/str as text
import std/json as j
import std/owned_set as sets
import std/collections: str_set_keyed
scan(s str) uint uses alloc:
 keys=str_set_keyed(7,11)
 use owned=sets.new()
 n=0
 for word in text.split_ascii_whitespace(s): n+=word.len
 for key in keys: n+=key.len
 for key in owned: n+=key.len
 for field,value in j.obj_iter(s): n+=field.len+value.len
 n
`
  const { text, mixed, paused } = read(scan, 3)
  assert.ok(!paused && !mixed, text)
  assert.match(text, /for word := range text\.split_ascii_whitespace\(s\)/)
  assert.match(text, /for key := range keys/)
  assert.match(text, /for key := range owned/)
  assert.match(text, /for field, value := range j\.obj_iter\(s\)/)
  const local = read(scan.replaceAll('std/', 'local/'), 3)
  assert.match(local.text, /for _, word := range text\.split_ascii_whitespace\(s\)/)
  assert.match(local.text, /for _, key := range keys/)
  assert.match(local.text, /for _, key := range owned/)
  const receivers = `import std/cli as command
import std/yaml
struct Args: xs const []str
Args.values(name str) const []str: xs
size(a const *command.Args,b const *Args,s str) uint!bad_yaml uses alloc:
 d=yaml.parse(s)?
 total=0
 for v in a.values("o"): total+=v.len
 for v in b.values("o"): total+=v.len
 for p in d.entries(0): total+=p.1
 total
struct Reader: doc const *yaml.Doc
pick(r Reader) uint:
 for pair in r.doc.entries(0): return pair.1
 0
`
  const view = read(receivers, 3)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.match(view.text, /d, err := yaml\.parse\(s\)/)
  assert.match(view.text, /for v := range a\.values/)
  assert.match(view.text, /for _, v := range b\.values/)
  assert.match(view.text, /for p := range d\.entries/)
  assert.match(view.text, /total \+= p\.Second/)
  assert.match(view.text, /for pair := range r\.doc\.entries/)
  assert.match(view.text, /return pair\.Second/)
  const site = view.sites.find(s => s.start === receivers.indexOf('p.1') + 2)
  assert.ok(site && view.text.startsWith('Second', site.at), view.text)
}

function checkNestedSlice(read, style, result) {
  const { text, mixed, paused } = read(`struct Record: data const []uint
Record.iter()${result}: data
struct Wrap: row Record
sum(w Wrap) uint:
 total=0
 for i,v in w.row.iter(): total+=i+v
 for v in w.row.iter(): total+=v
 total
`, style)
  assert.ok(!mixed && !paused, text)
  if (style === 1) assert.match(text, /for i, v in enumerate\(w\.row\.iter\(\)\)/)
  if (style === 2) assert.match(text, /of w\.row\.iter\(\)\.entries\(\)/)
  if (style === 3) assert.match(text, /for _, v := range w\.row\.iter\(\)/)
}

function checkItemType(read, style) {
  const src = `import std/collections: Deque
import std/vec
struct Batch: rows vec.Vec<(uint,uint)>
drain(batch *Batch) uint uses alloc:
 n=0
 for row in batch.rows.into_iter(): n+=row.1
 n
sum(xs iter.Items<(uint,uint)>,ys Deque<(uint,uint)>,rows const [](uint,uint),other ?const [](uint,uint,uint)) uint uses alloc:
 total=0
 for p in xs: total+=p.1
 for q in ys: total+=q.0
 for r in ys.iter(): total+=r.1
 items=iter.items(rows)
 refs=iter.refs(rows)
 if rows=other:
  for s in items: total+=s.0+rows.len
  for ref in refs:
   alias=ref
   total+=ref.1+alias.0+(*alias).1
 for ptr in iter.refs(rows): total+=(*ptr).0
 for chunk in iter.chunks(rows,2):
  saved=chunk
  for pair in saved: total+=pair.1
 for win in iter.windows(rows,1): total+=win[0].0
 total
`
  const { text, mixed, paused, sites } = read(src, style)
  assert.ok(!mixed && !paused, text)
  for (const field of ['p.1', 'q.0', 'r.1', 's.0', 'ref.1', 'alias.0', '(*alias).1', '(*ptr).0', 'pair.1', 'win[0].0', 'row.1']) {
    const name = field.slice(0, -2)
    const digit = field.at(-1)
    const word = digit === '0' ? 'First' : 'Second'
    const base = name.startsWith('(*') ? 'deref(' + name.slice(2)
      : ['ref', 'alias'].includes(name) ? 'deref(' + name + ')' : name
    const rendered = style === 3 ? name + '.' + word : base + '[' + digit + ']'
    const at = text.indexOf(rendered)
    assert.notEqual(at, -1, text)
    const from = src.indexOf(field) + field.length - 1
    const positions = sites.filter(site => site.start === from).map(site => site.at)
    assert.deepEqual(positions, [at + (style === 3 ? name.length : base.length) + 1], text)
  }
}

module.exports = function checkPairLoop(read, preview, style) {
  checkItemType(read, style)
  for (const result of [' const []uint', '']) checkNestedSlice(read, style, result)
  if (style === 3) {
    checkSdkIteration(read)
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
