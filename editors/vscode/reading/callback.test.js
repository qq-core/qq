const assert = require('node:assert/strict')

function explicitGeneric(read) {
  const source = `struct Box<T>: value T
apply<T>(value T, f Fn(T) T) T: f(value)
project<Src,Dst>(value Src, f Fn(Src) Dst) Dst: f(value)
read_slot<T>(ptr const *T, f Fn(const *T) uint) uint: f(ptr)
_swap<Src,Dst>(value Dst, f Fn(Dst) Src) Src: project<Dst,Src>(value, |slot| f(slot))
_wrap<T>(box Box<T>) Box<T>: apply<Box<T>>(box, |entry| entry)
_shadow(apply fn(bool,Fn(bool) bool) bool) bool: apply(true, |flag| !flag)
_typed(n uint) bool: project<uint,bool>(n, |number uint| number>0)
_follow(slot const *const *uint) uint: read_slot<const *uint>(slot, |ptr| **ptr)
`
  const { text, lines, sites, paused, mixed } = read(source, 3)
  assert.ok(!paused && !mixed, text)
  const signatures = [
    /func\(slot Dst\) Src/,
    /func\(entry Box\[T\]\) Box\[T\]/,
    /func\(flag bool\) bool/,
    /func\(number uint\) bool/,
    /func\(\s*ptr \/\* readonly \*\/ \*\/\* readonly \*\/ \*uint,?\s*\) uint/
  ].map(pattern => {
    const match = pattern.exec(text)
    assert.ok(match, text)
    return match
  })
  const written = source.indexOf('|number uint|') + '|number '.length
  const authored = signatures[3].index + 'func(number '.length
  assert.ok(sites.some(s => s.at === authored && s.start === written && s.value === 'uint'))
  assert.equal(lines[text.slice(0, authored).split('\n').length - 1], source.slice(0, written).split('\n').length)
  for (const [i, name] of ['slot', 'entry', 'flag', 'number', 'ptr'].entries()) {
    const match = signatures[i]
    const start = match.index + match[0].indexOf(name)
    const end = match.index + match[0].length
    assert.ok(sites.some(s => s.at === start && s.start === source.indexOf('|' + name) + 1))
    const last = i === 3 ? authored : start
    assert.ok(!sites.some(s => s.at > last && s.at < end))
  }

  const ownedSource = `apply<T>(value T,f OwnedFn(T) T) T uses alloc: f(value)
choose(n uint,increment uint) uint uses alloc:
 apply<uint>(n, move |x| { x+increment })
`
  const owned = read(ownedSource, 3)
  assert.ok(!owned.mixed && !owned.paused, owned.text)
  const moved = /move\(\s*func\(x uint\) uint/.exec(owned.text)
  assert.ok(moved, owned.text)
  const binding = moved.index + moved[0].indexOf('x uint')
  const original = ownedSource.indexOf('|x|') + 1
  assert.ok(owned.sites.some(site => site.at === binding && site.start === original && site.value === 'x'))
  assert.equal(owned.lines[owned.text.slice(0, binding).split('\n').length - 1], ownedSource.slice(0, original).split('\n').length)
  assert.ok(!owned.sites.some(site => site.at > binding && site.at < moved.index + moved[0].length))

  const tupleSource = `project<T,U>(value T,f Fn(T) U) U: f(value)
pair(n uint) (uint,bool): project<uint,(uint,bool)>(n, |x| (x,x>0))
`
  const tuple = read(tupleSource, 3)
  assert.ok(tuple.mixed && !tuple.paused, tuple.text)
  assert.match(tuple.text, /\/\/ qq \| pair\(n uint\).*project<uint,\(uint,bool\)>/)
  assert.doesNotMatch(tuple.text, /func\(x uint\) Tuple\[/)

  const declaredTuple = read(`project_pair<T>(value T,f Fn(T) (T,bool)) (T,bool): f(value)
pair(n uint) (uint,bool): project_pair<uint>(n, |x| (x,x>0))
`, 3)
  assert.ok(!declaredTuple.mixed && !declaredTuple.paused, declaredTuple.text)
  assert.match(declaredTuple.text, /func\(x uint\) \(uint, bool\)/)
}

function movedFallback(read) {
  const plain = `import std/par
struct Counter: total uint
main() int uses alloc sync:
 lock=par.shared_lock(Counter{})
 shared=lock.clone()
 use group=par.scope()
 group.spawn(move || { // entry 🚦
  // before lock λ
  label="λ🚦} // literal"
  _=label
  shared.mutate(|c *Counter| {
   c.total++ // one increment
  }) // released
 }) !thread: return 7 // spawn failure
 group.wait() // joined
 (lock.get().total-1) as int
`
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = plain.replaceAll('\n', eol)
    const view = read(source, 3)
    assert.ok(view.mixed && !view.paused, view.text)
    assert.doesNotMatch(view.text, /^\/\/ qq \| main/m)
    assert.match(view.text, /defer group\.close\(\)/)
    assert.match(view.text, /if err := group\.spawn\(\/\* qq \*\/ move/)
    assert.match(view.text, /err != nil.*"thread"/)
    assert.match(view.text, /group\.wait\(\)/)
    const binding = source.indexOf('use group=') + 'use '.length
    const group = view.sites.filter(site => site.start === binding)
    assert.equal(group.length, 1, view.text)
    assert.equal(view.lines[row(view.text, group[0].at) - 1], row(source, binding))
    const marker = '/* qq */ '
    const from = source.indexOf('move || {')
    const to = source.indexOf('}) !thread', from) + 1
    const start = view.text.indexOf(marker) + marker.length
    const span = source.slice(from, to).replaceAll(eol, '\n')
    assert.equal(view.text.slice(start, start + span.length), span)
    for (const token of ['move', '"λ🚦} // literal"', 'shared.mutate', 'mutate', 'Counter', 'total']) {
      const at = source.indexOf(token, from)
      const links = view.sites.filter(site => site.start === at)
      assert.equal(links.length, 1, token)
      assert.equal(view.lines[row(view.text, links[0].at) - 1], row(source, at), token)
      assert.equal(links[0].at - start, source.slice(from, at).replaceAll(eol, '\n').length, token)
    }
    for (const note of ['entry 🚦', 'before lock λ', 'one increment', 'released', 'spawn failure', 'joined']) {
      const at = view.text.indexOf(`// ${note}`)
      assert.ok(at >= 0, note)
      assert.equal(view.text.lastIndexOf(`// ${note}`), at, note)
      assert.equal(view.lines[row(view.text, at) - 1], row(source, source.indexOf(`// ${note}`)), note)
    }
  }
  const two = `import std/par
adjust<F>(f F,n uint) uint uses alloc sync: f()+n
main() int uses alloc sync:
 lock=par.shared_lock<uint>(23)
 shared=lock.clone()
 total=adjust(move || {
  _=shared.strong_count()
  shared.get()
 },2)
 (total-25) as int
`
  const sibling = read(two, 3)
  assert.ok(sibling.mixed && !sibling.paused, sibling.text)
  assert.match(sibling.text, /\/\* qq \*\/ move \|\| \{/)
  const suffix = sibling.text.split('},\n').at(-1)
  assert.match(suffix, /^\s*2,\n\s*\)/)
  const arg = sibling.sites.find(site => site.start === two.indexOf('},2)') + 2)
  assert.ok(arg, sibling.text)
  assert.equal(sibling.lines[row(sibling.text, arg.at) - 1], row(two, arg.start))
}

function bracedScopedFallback(read) {
  const fixture = `import std/par
import std/vec

total() uint uses alloc sync:
 use lock=par.shared_lock(vec.new<uint>()) // acquired
 lock.mutate(|v *Vec<uint>| { // entry 🚦
  // inside λ
  v.push(10)
  v.push(20) // last write
 }) // released
 lock.with_mut(|v *Vec<uint>| v.len)
`
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  const marker = '/* qq */ '
  for (const eol of ['\n', '\r\n']) {
    const source = fixture.replaceAll('\n', eol)
    const view = read(source, 3)
    assert.ok(view.mixed && !view.paused, view.text)
    assert.match(view.text, /func total\(\) uint/)
    assert.match(view.text, /defer lock\.close\(\)/)
    assert.match(view.text, /return lock\.with_mut\(/)
    assert.doesNotMatch(view.text, /^\/\/ qq \| total/m)
    const from = source.indexOf('|v *Vec<uint>|')
    const to = source.indexOf('}) // released', from) + 1
    const start = view.text.indexOf(marker) + marker.length
    const span = source.slice(from, to).replaceAll(eol, '\n')
    assert.equal(view.text.slice(start, start + span.length), span)
    const local = source.slice(from, to)
    for (const match of local.matchAll(/\b(?:v|Vec|uint|push|10|20)\b/g)) {
      const at = from + match.index
      const hits = view.sites.filter(site => site.start === at)
      assert.equal(hits.length, 1, [match[0], view.text])
      assert.equal(hits[0].at, start + source.slice(from, at).replaceAll(eol, '\n').length)
      assert.equal(view.lines[row(view.text, hits[0].at) - 1], row(source, at), match[0])
    }
    for (const note of ['acquired', 'entry 🚦', 'inside λ', 'last write', 'released']) {
      const at = view.text.indexOf(`// ${note}`)
      assert.ok(at >= 0, view.text)
      assert.equal(view.text.lastIndexOf(`// ${note}`), at, note)
      assert.equal(view.lines[row(view.text, at) - 1], row(source, source.indexOf(`// ${note}`)), note)
    }
  }
  const opening = fixture.indexOf('|v *Vec<uint>|')
  const closing = fixture.indexOf('}) // released', opening)
  const onOneRow = read(fixture.slice(0, opening) + '|v *Vec<uint>| { v.push(10); v.push(20) }' +
    fixture.slice(closing + 1), 3)
  assert.match(onOneRow.text, /lock\.mutate\(\/\* qq \*\/ \|v \*Vec<uint>\| \{ v\.push\(10\); v\.push\(20\) \}/)
}

function booleanBranches(read) {
  const input = `score(value uint) uint:
 ready=|| {
  // Observe the callback branch λ
  if value==0 {false}
  elif value==1 {return true}
  else {
   shifted=value+1
   if shifted==3 {true}
   else {shifted>5}
  }
 }
 if ready(): return 10
 20
`
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = input.replaceAll('\n', eol)
    const view = read(source, 3)
    assert.ok(!view.paused && !view.mixed, view.text)
    assert.match(view.text, /ready := func\(\) bool \{[\s\S]*return false/)
    assert.match(view.text, /if shifted == 3 \{\s+return true\s+\} else \{\s+return shifted > 5/)
    assert.deepEqual(view, read(source, 3))
    const comment = '// Observe the callback branch λ'
    assert.equal(view.lines[row(view.text, view.text.indexOf(comment)) - 1], row(source, source.indexOf(comment)))
    for (const token of source.matchAll(/\b(?:shifted|ready|true|false)\b/g)) {
      const links = view.sites.filter(site => site.start === token.index)
      assert.deepEqual(links.map(site => site.value), [token[0]], view.text)
      assert.equal(view.lines[row(view.text, links[0].at) - 1], row(source, token.index), token[0])
    }
  }
  const explicit = read(`decide(value uint) bool:
 ready=|| {
  if value==0 {return false}
  else {return value<4}
 }
 ready()
`, 3)
  assert.ok(!explicit.paused && !explicit.mixed, explicit.text)
  assert.match(explicit.text, /ready := func\(\) bool \{[\s\S]*return value < 4/)

  const uncertain = read(`shadow(bool uint, value uint) bool:
 ready=|| {
  if value==0 {true}
  else {value>bool}
 }
 ready()
report(value uint) uses io:
 write=|| {
  if value==0 {return}
  else {print_u(value)}
 }
 write()
`, 3)
  assert.ok(!uncertain.paused && uncertain.mixed, uncertain.text)
  for (const name of ['shadow', 'report']) assert.ok(uncertain.text.includes('// qq | ' + name + '('), uncertain.text)
  assert.doesNotMatch(uncertain.text, /func\(\) bool/)
}

function checkBorrowed(read, style) {
  const borrowed = `import std/vec as rows
import std/map
pick<T>(v const *T,f Fn(const *T) uint) uint: f(v)
pick_pair(v const *(uint,uint)) uint:
 pick<(uint,uint)>(v,|item| item.0+(*item).1)
count(xs *rows.Vec<(uint,uint)>,d map.Map<uint,(uint,uint)>) uint uses alloc:
 xs.sort_by_key(|x| x.0+(*x).1)
 xs.sort_by_key(|t const *(uint,uint)| (*t).0+t.1)
 xs.sort_by(|a,b| (a.1 as int)-(b.0 as int))
 grouped=d.into_entries()
 grouped.retain(|r| (*r).1.0>0)
 if xs.any(|p| p.1>0): return grouped.len
 0
`
  const view = read(borrowed, style)
  assert.ok(!view.mixed && !view.paused, view.text)
  for (const [input, go, other] of [
    ['item.0', 'item.First', 'deref(item)[0]'], ['(*item).1', '(*item).Second', 'deref(item)[1]'],
    ['x.0', 'x.First', 'deref(x)[0]'], ['(*x).1', '(*x).Second', 'deref(x)[1]'],
    ['(*t).0', '(*t).First', 'deref(t)[0]'], ['t.1', 't.Second', 'deref(t)[1]'],
    ['a.1', 'a.Second', 'deref(a)[1]'], ['b.0', 'b.First', 'deref(b)[0]'],
    ['(*r).1.0', '(*r).Second.First', 'deref(r)[1][0]']
  ]) {
    assert.ok(view.text.includes(style === 3 ? go : other), view.text)
    const at = borrowed.indexOf(input) + input.length - 1
    const site = view.sites.find(s => s.start === at)
    const digit = borrowed[at]
    assert.equal(site?.value, style === 3 ? (digit === '0' ? 'First' : 'Second') : digit, input)
  }
}

module.exports = function checkCallbacks(read, style) {
  checkBorrowed(read, style)
  if (style === 3) {
    const buffer = read(`import std/str as text
struct Counter: n uint
Counter.push(s str) uint: n+s.len
main() uses alloc:
 use b=text.to_upper("x")
 write=|| b.push("y")
 write()
`, style)
    assert.ok(!buffer.paused && !buffer.mixed, buffer.text)
    assert.match(buffer.text, /write := func\(\) \{\s+b\.push\("y"\)\s+\}/)
    explicitGeneric(read)
    booleanBranches(read)
    movedFallback(read)
    bracedScopedFallback(read)
    const input = `struct Row: id uint
invoke(f Fn(uint) uint) uint: f(7)
fold(xs *Vec<Row>):
 xs.sort_by(|a,b| (a.id as int)-(b.id as int))
_implicit() uint: invoke(|x| x+1)
_explicit() uint: invoke(|y uint| y+1)
explicit(xs *Vec<Row>):
 xs.sort_by(|a,b const *Row| (a.id as int)-(b.id as int))
`
    const output = read(input, style)
    const scoped = input + `probe(n uint) uint:
 value=invoke(|x| x+1)
 x=value+n
 x
`
    const tracked = read(scoped, style)
    assert.ok(tracked.text.includes('x := value + n'), tracked.text)
    assert.ok(!output.paused && !output.mixed, output.text)
    assert.match(output.text, /invoke\(func\(x uint\) uint/)
    assert.match(output.text, /sort_by\(func\(a \/\* readonly \*\/ \*Row/)
    for (const site of output.sites) {
      const row = output.text.slice(0, site.at).split('\n').length - 1
      assert.equal(output.lines[row], input.slice(0, site.start).split('\n').length, site.value)
    }
    for (const word of ['Row|', 'uint|', 'x|', 'b const']) {
      assert.ok(output.sites.some(s => s.start === input.indexOf(word)), word)
    }
  }
  const source = `_check<F>(f F,n uint) bool: f(n)
_owned(n uint) bool: _check(move |i uint| { next=i+1; next>n },1)
_scoped(n uint) bool: _check(|i uint| { next=i+1; return next>n },1)
_visit(root uint) bool!bad:
 if root==0: fail bad
 _check(|i uint| { if i>root: return false; true },1)
_typed(f OwnedFn(uint) uint) uint uses alloc: f(1)
_shadow(move uint) uint uses alloc: _typed(move |i| { i+move })
`
  const view = read(source, style)
  assert.ok(!view.paused && !view.mixed, view.text)
  assert.match(view.text, [/_check\(move\(task\), 1\)/, /_check\(move\(\(i: number\) =>/, /_check\(move\(func\(i uint\) bool/][style - 1])
  assert.equal((view.text.match(/_check\(move\(/g) || []).length, 1)
  assert.match(view.text, /_typed\(qq\.move\(/)
  const at = view.text.indexOf('next > n')
  assert.ok(view.sites.some(site => site.symbol && site.start === source.indexOf('next>n') && site.at === at))
  assert.equal(view.lines[view.text.slice(0, at).split('\n').length - 1], 2)
  if (style === 3) {
    assert.match(view.text, /return true\s+\}, 1\), nil/)
    assert.match(view.text, /qq\.move\(func\(i uint\) uint/)
    const unknown = read('_apply<F>(f F) uint: f()\n_unknown(n uint) uint: _apply(move || { next=n+1; next })\n', style)
    assert.match(unknown.text, /_apply\(move\(func\(\) auto/)
    const unresolved = read('import std/par\n_worker(lock par.SharedLock<uint>): move || { g=lock.lock(); g.set(1) }\n', style)
    assert.match(unresolved.text, /qq \| _worker/)
    const nested = read(`_scope() uint:
 a=2
 b=3
 f=move || {
  a,b=(a+1,b+2)
  g=move || {
   a,b=(a+1,b+2)
   a+b
  }
  a,b=(a,b+g())
  a+b
 }
 a,b=(a+1,b+2)
 a+b+f()
`, style)
    assert.equal((nested.text.match(/a, b := a \+ 1, b \+ 2/g) || []).length, 2)
    assert.match(nested.text, /a, b = a, b \+ g\(\)/)
    assert.match(nested.text, /a, b = a \+ 1, b \+ 2/)
    const conditional = read('_scope(flag bool) uint:\n a=1; b=1\n f=move || { a,b=if flag: (a+1,b+1) else: (b,a); a+b }\n f()\n', style)
    assert.match(conditional.text, /qq \| _scope/)
    const errors = read(`_bad() uint!bad: fail bad
_check(n uint) bool!bad:
 f=move |x uint| { if x==0: fail bad; x>0 }
 f(n)?
_another(n uint) uint!bad:
 f=move |x uint| { if x==0: _=_bad()?; x }
 f(n)?
`, style)
    assert.match(errors.text, /qq \| _check/)
    assert.match(errors.text, /qq \| _another/)
  }
  if (style === 1) checkPythonHeaders(read)
}

function checkPythonHeaders(read) {
  const commented = `_apply(a Fn(uint) uint,b Fn(uint) uint) uint: a(2)+b(5)
main() int:
 result=_apply( // call
  // before first
  |x uint| { // first header
   first=x+1
   first+1 // first tail
   // first trailer
  }, // separator
  // before second
  |y uint| { // second header
   second=y+2
   second+3
   // second trailer
  }) // closing
 (result-14) as int
`
  const plain = commented.replace(/^ +\/\/[^\n]*\n| +\/\/[^\n]*/gm, '')
  const row = (text, offset) => text.slice(0, offset).split('\n').length
  for (const fixture of [plain, commented]) {
    for (const eol of ['\n', '\r\n']) {
      const source = fixture.replaceAll('\n', eol)
      const reading = read(source, 1)
      assert.ok(!reading.paused && !reading.mixed, reading.text)
      assert.ok(reading.lines.every((n, i, rows) => i === 0 || rows[i - 1] <= n), reading.lines)
      for (const [text, skip] of [
        ['|x uint|', 1], ['|x uint|', 3], ['|y uint|', 1], ['|y uint|', 3], ['first=', 0], ['second=', 0],
      ]) {
        const offset = source.indexOf(text) + skip
        const links = reading.sites.filter(site => site.start === offset)
        assert.equal(links.length, 1, text)
        assert.equal(reading.lines[row(reading.text, links[0].at) - 1], row(source, offset), text)
      }
      if (fixture === plain) {
        assert.ok(!reading.lines.includes(row(source, source.indexOf('result=_apply('))), reading.text)
        continue
      }
      const output = reading.text.split('\n')
      for (const [comment, line] of [
        ['call', '    # call'], ['before first', '    # before first'],
        ['first header', '    def task(x: uint):  # first header'],
        ['first tail', '        return first + 1  # first tail'], ['first trailer', '        # first trailer'],
        ['separator', '    # separator'], ['before second', '    # before second'],
        ['second header', '    def qq_task1(y: uint):  # second header'],
        ['second trailer', '        # second trailer'], ['closing', '    result = _apply(task, qq_task1)  # closing'],
      ]) {
        const index = output.indexOf(line)
        assert.ok(index >= 0, reading.text)
        assert.equal(reading.lines[index], row(source, source.indexOf(`// ${comment}`)), comment)
      }
    }
  }
  const inline = `_apply(a Fn(uint) uint) uint: a(2)
main() int:
 result=_apply(|x uint| { first=x+1; first+1
 })
 (result-4) as int
`
  for (const eol of ['\n', '\r\n']) {
    const source = inline.replaceAll('\n', eol)
    const reading = read(source, 1)
    const start = source.indexOf('_apply(|x')
    const invocation = reading.sites.find(site => site.start === start)
    assert.ok(!reading.paused && !reading.mixed && invocation, reading.text)
    assert.equal(reading.lines[row(reading.text, invocation.at) - 1], row(source, start), 'inline invocation')
  }
}
