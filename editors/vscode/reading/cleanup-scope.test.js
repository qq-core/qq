const assert = require('node:assert/strict')

function checkLocalScalarCalls(read, preview, style) {
  const source = `import std/str as words
struct Handle: n uint
Handle.close() {}
size(n uint) uint: n+1
count(): 42
negative(): -7
keep(n uint): n
cast_count(n uint): n as int
checked(n uint) !empty:
 if n==0: fail empty
 n
make_handle(n uint): Handle{n}
keep_type<str>(x str) str: x
plain_calls(flag bool,x uint) uint:
 if flag:
  use first=size(x)
  first++
  use second=checked(first) !empty: return 0
  return first+second
 0
propagated(n uint) uint!empty:
 use third=checked(n)?
 use copied=keep(third)
 use fourth=checked(copied)?
 use inferred_count=count()
 fourth+inferred_count
neg() int:
 use value=negative()
 use converted=cast_count(1)
 value+converted
label() str: "abc"
label_length<str>(x str) uint:
 use text=label()
 text.len
resources(size fn(uint) Handle,n uint,s str) uint uses alloc:
 use scalar=keep(n)
 use shadow=size(scalar)
 use owned=make_handle(n)
 use generic=keep_type(Handle{5})
 use imported=words.buf_from(s)
 shadow.n+owned.n+generic.n+imported.len
`
  const {sites, ...view} = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  const {text, lines} = view
  const plain = text.slice(text.indexOf('plain_calls'), text.indexOf('resources'))
  assert.doesNotMatch(plain, /closing\(|ExitStack|using |DisposableStack|\.close\(/)
  assert.match(plain, [/first = size\(x\)/, /let first = size\(x\)/, /first := size\(x\)/][style - 1])
  assert.match(plain, [/except empty:/, /err\.tag === "empty"/, /err\.Error\(\) == "empty"/][style - 1])
  assert.match(plain, [/third = checked\(n\)/, /const third = checked\(n\)/, /third, err := checked\(n\)/][style - 1])
  assert.match(plain, [/fourth = checked\(copied\)/, /const fourth = checked\(copied\)/, /fourth, err := checked\(copied\)/][style - 1])
  assert.match(plain, [/copied = keep\(third\)/, /const copied = keep\(third\)/, /copied := keep\(third\)/][style - 1])
  assert.match(plain, [/inferred_count = count\(\)/, /const inferred_count = count\(\)/, /inferred_count := count\(\)/][style - 1])
  assert.match(plain, [/value = negative\(\)/, /const value = negative\(\)/, /value := negative\(\)/][style - 1])
  assert.match(plain, [/converted = cast_count\(1\)/, /const converted = cast_count\(1\)/, /converted := cast_count\(1\)/][style - 1])
  assert.match(plain, [/text = label\(\)/, /const text = label\(\)/, /text := label\(\)/][style - 1])
  const owned = text.slice(text.indexOf('resources'))
  const cleanup = [/closing\(/g, /using (?:shadow|owned|generic|imported) =/g, /defer \w+\.close\(\)/g]
  assert.equal(owned.match(cleanup[style - 1])?.length, 4, owned)
  for (const name of ['first', 'second', 'third', 'fourth', 'copied', 'inferred_count', 'scalar', 'value', 'converted', 'text']) {
    const start = source.indexOf(`use ${name}=`) + 4
    const hits = sites.filter(s => s.start === start)
    assert.equal(hits.length, 1, name)
    assert.equal(lines[text.slice(0, hits[0].at).split('\n').length - 1], source.slice(0, start).split('\n').length)
  }
}

function checkPlainLocalRecords(read, preview, style) {
  const source = `// A plain record keeps the previous callback 🪴
struct Snapshot: left,right uint
struct Handle: n uint
Handle.close() uses io: print_u(n)
struct Wrapper: owned Handle
plain() uint uses io:
 defer print_u(4)
 use model=Snapshot{
  5, // First field
  7
 }
 use other=Snapshot{left: 1,right: 2}
 return model.right+other.left
owning() uint uses io:
 use item=Wrapper{owned: Handle{9}}
 item.owned.n
`
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const input = source.replaceAll('\n', eol)
    const { sites, ...view } = read(input, style)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(input, style), view)
    const body = text.slice(text.indexOf('plain('), text.indexOf('owning('))
    assert.doesNotMatch(body, /closing\(|\.enter_context\(|\.use\(|\.adopt\(|new Snapshot\(/)
    assert.match(body, style === 1 ? /model = Snapshot\(/ : /const model = \/\*\* @type \{Snapshot\}/)
    assert.match(body, style === 1 ? /other = Snapshot\(left=1, right=2\)/ : /const other = \{ left: 1, right: 2 \}/)
    assert.match(body, style === 1 ? /\.callback/ : /\.defer\(/)
    assert.match(text.slice(text.indexOf('owning(')), style === 1 ? /closing\(Wrapper/ : /using item =/)
    for (const site of sites) assert.equal(lines[row(text, site.at) - 1], row(input, site.start), site.value)
    for (const name of ['model', 'other']) {
      assert.equal(sites.filter(site => site.start === input.indexOf(`use ${name}=`) + 4).length, 1, text)
    }
  }
}

function checkInterleavedJavaScript(read, preview) {
  const fixture = `// Labels follow the caller 🏮
struct Handle: n uint
Handle.close() uses io: print_u(n)
make(n uint) Handle: Handle{n}
probe(flag bool) uint uses io:
 use outer=make(1)
 defer print_u(2)
 use scalar=7
 if flag:
  use inner=make(3)
  defer print_u(4)
  use fresh=make(5)
  return outer.n+inner.n+fresh.n
 use late=make(6)
 defer print_u(7)
 late.n+scalar
`
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const { sites, ...view } = read(source, 2)
    const {text, lines} = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, 2), view)
    const stacks = [...text.matchAll(/using (\w+) = new DisposableStack\(\)/g)].map(match => match[1])
    assert.equal(stacks.length, 2, text)
    const [outer, inner] = stacks
    for (const expected of [
      `const outer = ${outer}.adopt(make(1), item => $close$Handle.call(item))`,
      `const inner = ${inner}.adopt(make(3), item => $close$Handle.call(item))`, 'const scalar = 7',
      `const fresh = ${inner}.adopt(make(5), item => $close$Handle.call(item))`,
      `const late = ${outer}.adopt(make(6), item => $close$Handle.call(item))`,
      `${outer}.defer(() => {\n    print_u(7)`,
    ]) assert.ok(text.includes(expected), text)
    for (const { index, 1: name } of source.matchAll(/use (\w+)=/g)) {
      const hits = sites.filter(site => site.start === index + 4)
      assert.equal(hits.length, 1, text)
      assert.equal(hits[0].sourceValue ?? hits[0].value, name)
      const row = text.slice(0, hits[0].at).split('\n').length - 1
      assert.equal(lines[row], source.slice(0, index).split('\n').length, name)
    }
  }
}

module.exports = function checkCleanupScope(read, preview, style) {
  checkLocalScalarCalls(read, preview, style)
  if (style !== 3) checkPlainLocalRecords(read, preview, style)
  if (style !== 3) require('./cleanup-array.test')(read, preview, style)
  if (style === 2) {
    checkInterleavedJavaScript(read, preview)
    require('./cleanup-js.test')(read, preview)
  }
  if (style === 3) {
    // The failure arm still sees the incoming handle. Register only the successful one.
    const guarded = `struct Handle: n uint
Handle.close() {}
acquire(n uint) Handle!bad:
 if n==0: fail bad
 Handle{n}
probe(h Handle,n uint) uint:
 if n<2:
  use h=acquire(n) !bad:
   return h.n
  return h.n
 h.n
again(h uint) uint:
 use h=Handle{h}
 h.n
`
    const { sites, ...view } = read(guarded, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(guarded, style), view)
    const go = view.text.replace(/\s+/g, ' ')
    const name = go.match(/(qq_resource\d+), err := acquire\(n\)/)?.[1]
    assert.ok(name, go)
    const branch = `if err != nil && (err.Error() == "bad") { return h.n } h := ${name}`
    assert.ok(go.includes(`${branch} onBlockExit(func() { h.close() }) return h.n`), go)
    assert.ok(go.includes('func again(h uint) uint { { h := Handle{h} defer h.close() return h.n } }'), go)
    const binding = sites.find(s => s.start === guarded.indexOf('h=acquire'))
    assert.equal(binding?.value, name)
    assert.equal(binding.sourceValue, 'h')
    for (const { index } of guarded.matchAll(/\bh\b/g)) {
      const hit = sites.find(s => s.start === index)
      assert.equal(hit?.sourceValue ?? hit?.value, 'h')
      const row = view.text.slice(0, hit.at).split('\n').length - 1
      assert.equal(view.lines[row], guarded.slice(0, index).split('\n').length)
    }
    const wildcard = read(`import std/str.*
${guarded}
get(m uint) uint uses alloc:
 use buf_from=acquire(m) !bad: return buf_from("hello").len
 buf_from.n
`, style)
    const readLength = /return (?:uint\(len\(buf_from\("hello"\)\)\)|len\(buf_from\("hello"\)\))/
    assert.match(wildcard.text, new RegExp(readLength.source + /\s+\}\s+buf_from := qq_resource\d+/.source))
    const receiver = read(`struct Outer: n uint
struct Handle: n uint
Handle.close() {}
Outer.get() uint:
 use self=Handle{1}
 n+self.n
`, style)
    assert.ok(!receiver.paused && receiver.mixed, receiver.text)
  }
  const mixed = `struct Handle: n uint
Handle.close() uses io: print_u(n)
init(n uint) Handle: Handle{n}
checked(n uint) Handle!bad:
 if n==0: fail bad
 Handle{n}
run(n uint) uint uses io:
 defer print_u(9)
 for i..2:
  use first=init(i+1)
  defer print_u(8)
  use guarded=checked(n) !bad:
   if i==0: continue
   return first.n
  if i>0: break
  _=guarded.n
 n
`
  for (const input of [mixed, mixed.replaceAll('\n', '\r\n')]) {
    const {sites, ...view} = read(input, style)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.deepEqual(preview(input, style), view)
    if (style === 2) {
      const cleanup = [
        String.raw`using (\w+) = new DisposableStack\(\)[\s\S]+`,
        String.raw`\1\.defer\(\(\) => \{\s+print_u\(8\)[\s\S]+`,
        String.raw`const guarded = \1\.adopt\(qq_resource\d+, item => \$close\$Handle\.call\(item\)\)`,
      ].join('')
      assert.match(view.text, new RegExp(cleanup))
    }
    for (const name of ['first', 'guarded']) {
      const start = input.indexOf(`use ${name}=`) + 4
      const links = sites.filter(site => (site.sourceValue ?? site.value) === name && site.start === start)
      assert.equal(links.length, 1, name)
      const row = view.text.slice(0, links[0].at).split('\n').length - 1
      assert.equal(view.lines[row], input.slice(0, start).split('\n').length, name)
      if (name === 'guarded' && style === 2) assert.match(links[0].value, /^qq_resource\d+$/)
    }
  }

  const rebinding = `import handle: Handle
shadow(x uint,data ?Handle,fallback Handle):
 held=fallback
 if x=data:
  held=x
 use item=held
`
  const { sites: copies, ...updated } = read(rebinding, style)
  assert.deepEqual(preview(rebinding, style), updated)
  assert.ok(!updated.paused, updated.text)
  if (style === 3) {
    // The file does not establish whether the imported value needs an implicit close.
    assert.ok(updated.mixed, updated.text)
    assert.ok(updated.text.includes('if x=data:') && updated.text.includes('use item=held'), updated.text)
    const pointer = read(rebinding.replace('data ?Handle,fallback Handle', 'data ?*Handle,fallback *Handle'), style)
    assert.ok(!pointer.mixed && !pointer.paused, pointer.text)
    assert.match(pointer.text, /x := \*qq_option\d+[\s\S]*?held = x[\s\S]*?defer item\.close\(\)/)
  } else {
    assert.ok(!updated.mixed, updated.text)
    const preserve = ['closing(held)', 'using item = held'][style - 1]
    assert.ok(updated.text.includes(preserve), updated.text)
  }
  const held = copies.find(s => s.start === rebinding.lastIndexOf('held'))
  assert.ok(held && updated.lines[updated.text.slice(0, held.at).split('\n').length - 1] === 6, updated.text)

  const ambiguous = `import handle as h
field(input h.Holder):
 use item=input.len
`
  const field = read(ambiguous, style)
  assert.ok(field.mixed && field.text.includes('use item=input.len'), field.text)
  const bindings = `struct Handle: n uint
Handle.close() {}
struct Holder: len *Handle
get(holder Holder) uint:
 use item=holder.len
 item.n
size(s str) uint:
 use text=s
 use n=text.len
 n
inc(input uint) uint:
 use copy=input
 copy++
 copy
safe(xs []uint) uint:
 use count=xs.len
 count
plain() uint:
 use enabled=true
 use n=4
 if enabled: return n
 0
identity<str>(x str) str: x
retain() uint:
 use v=identity(Handle{5})
 v.n
`
  const { sites: links, ...rendered } = read(bindings, style)
  assert.ok(!rendered.mixed && !rendered.paused, rendered.text)
  assert.deepEqual(preview(bindings, style), rendered)
  const result = rendered.text
  // Preserve both the field's close operation and a generic return named str.
  const actions = result.match(/closing\(|using |\.close\(\)/g) || []
  assert.equal(actions.length, 2, result)
  assert.ok(result.includes(['closing(holder.len)', 'using item = holder.len', 'defer item.close()'][style - 1]))
  assert.ok(result.includes(['copy = input', 'let copy = input', 'copy := input'][style - 1]))
  if (style === 1) assert.ok(result.includes('n = byte_len(text)'), result)
  if (style === 2) assert.ok(result.includes('const n = byteLength(text)'), result)
  if (style === 3) assert.ok(result.includes('n := uint(len(text))'), result)
  for (const { index } of bindings.matchAll(/use (?:text|copy|n|count)=/g)) {
    const hits = links.filter(s => s.start === index + 4)
    assert.equal(hits.length, 1, result)
    const row = result.slice(0, hits[0].at).split('\n').length - 1
    assert.equal(rendered.lines[row], bindings.slice(0, index).split('\n').length)
  }

  const source = `import std/str
get(flag,second bool,s str) uint uses alloc:
 n uint=7
 x,y=if flag:
  use b=str.buf_from(s)
  (b.len,2)
 elif second:
  defer n++
  (n,2)
 else: (n,0)
 x+y+n
`
  const { sites, ...view } = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.deepEqual(preview(source, style), view)
  for (const operand of ['b.len', 'n,2']) {
    const start = source.lastIndexOf(operand)
    const site = sites.find(s => s.symbol && s.start === start)
    assert.ok(site, operand)
    const row = view.text.slice(0, site.at).split('\n').length - 1
    assert.equal(view.lines[row], source.slice(0, start).split('\n').length)
  }
  if (style === 1) {
    assert.match(view.text, /with closing\(str\.buf_from\(s\)\) as b:\n {12}x, y = \(byte_len\(b\), 2\)/)
    assert.match(view.text, /nonlocal n\s+n \+= 1\n {12}x, y = \(n, 2\)/)
  } else if (style === 2) {
    assert.match(view.text, /using b = str\.buf_from\(s\)\s+;\[x, y\] = \[byteLength\(b\), 2\]/)
  } else {
    assert.match(view.text, /onBlockExit\(func\(\) \{ b\.close\(\) \}\)\s+x, y = len\(b\), 2/)
  }
  if (style !== 3) {
    const trusted = read(`get(flag bool) uint:
 n uint=7
 x,y=if flag:
  trust:
   defer n++
   (n,2)
 else: (n,0)
 x+y+n
`, style)
    assert.ok(!trusted.paused && !trusted.mixed, trusted.text)
    if (style === 1) assert.match(trusted.text, /with trust\(\):\s+with ExitStack\(\)[\s\S]+\n {16}x, y = \(n, 2\)/)
    else assert.match(trusted.text, /\/\* trust \*\/ \{\s+using [\s\S]+\[x, y\] = \[n, 2\]/)
  }

  if (style === 2) {
    const input = `next() uint!oops: 9
main()!oops uses io:
 a=[1,2]
 print_u(8)
 (a as []uint)[0]=trust { next()? }
 a[1]=trust { next()? }
 print_u(a[0]+a[1])
`
    const { sites, ...view } = read(input, style)
    assert.deepEqual(preview(input, style), view)
    assert.match(view.text, /print_u\(8\)\n  \/\* trust \*\/ ;\(a as number\[\]\)\[0\] = next\(\)/)
    assert.ok(view.text.includes('/* trust */ a[1] = next()'))
    for (const token of ['a as', 'a[1]', 'next()?']) {
      const site = sites.find(s => s.start === input.indexOf(token))
      assert.ok(site, token)
      const row = view.text.slice(0, site.at).split('\n').length - 1
      assert.equal(view.lines[row], input.slice(0, site.start).split('\n').length)
    }
  }

  // A local binding can hide the function or module needed to acquire it.
  for (const input of [
    'import std/fs as disk\nload(path str) uses io:\n use disk=disk.open(path) !open: return\n',
    'import std/fs: open\nload(path str)!open uses io:\n use open=open(path)?\n',
    `import std/str
make(s str) str.Buf uses alloc: str.buf_from(s)
size(s str) uint uses alloc:
 use make=make(s)
 make.len
`
  ]) {
    const result = read(input, style)
    assert.ok(!result.paused && result.mixed === (style !== 3), result.text)
    if (style !== 3) assert.match(result.text, /qq \| +use /)
  }
  const wildcard = read('import std/str.*\nget(s str) uint uses alloc:\n use b=buf_from(s)\n b.len\n', style)
  assert.ok(!wildcard.paused && !wildcard.mixed, wildcard.text)

  if (style !== 3) {
    const source = `// Return after registering a callback 🪴
probe() uint uses io:
 defer print_u(4)
 use values=[7,8]
 return values[0]
`
    for (const eol of ['\n', '\r\n']) {
      const input = source.replaceAll('\n', eol)
      const { sites, ...view } = read(input, style)
      assert.ok(!view.paused && !view.mixed, view.text)
      assert.deepEqual(preview(input, style), view)
      assert.match(view.text, style === 1 ? /^ +values = \[7, 8\]$/m : /^ +const values = \[7, 8\]$/m)
      const start = input.indexOf('values=')
      const hits = sites.filter(site => site.start === start)
      assert.equal(hits.length, 1, view.text)
      assert.equal(view.lines[view.text.slice(0, hits[0].at).split('\n').length - 1], input.slice(0, start).split('\n').length)
    }
  }
}
