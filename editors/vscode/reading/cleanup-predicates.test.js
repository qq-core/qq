const assert = require('node:assert/strict')

const scalars = `// Predicate bindings keep their source rows 🪴
inferred(n uint): n==3
choose(n uint) int:
 use ready=inferred(n)
 use allowed=n in 2,3
 use ordered=1<n<5
 use inverse=!(ready&&allowed&&ordered)
 use signed=-7
 if inverse: return signed
 11
main() uses io:
 if choose(3)==11&&choose(1)==-7: puts("ok")
`

const resource = `
struct Handle: value uint
Handle.close() uses io: print_u(value)
control(flag bool) uint uses io:
 use handle=Handle{2}
 use check=flag&&handle.value==2
 if check: return handle.value
 0
`

function checkScalarCleanup(read, preview, style) {
  for (const ending of ['\n', '\r\n']) {
    const source = (scalars + resource).replaceAll('\n', ending)
    const { sites, ...view } = read(source, style)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, style), view)
    const plain = text.slice(0, text.indexOf('main('))
    assert.doesNotMatch(plain, /closing\(|ExitStack|\busing |DisposableStack|\.close\(/)
    const control = text.slice(text.indexOf('control('))
    const cleanup = [
      /closing\(/g,
      /\b(?:using handle =|const handle = qq_stack\d+\.adopt\()/g,
      /defer handle\.close\(\)/g,
    ][style - 1]
    assert.equal(control.match(cleanup)?.length, 1, control)
    assert.doesNotMatch(control, /\busing check|defer check\.close|closing\(flag/)
    assert.doesNotMatch(control, /\bcheck = qq_stack\d+\.(?:adopt|use)\(/)
    for (const { index, 1: name } of source.matchAll(/use (\w+)=/g)) {
      const original = index + 4
      const linked = sites.filter(site => site.start === original)
      assert.equal(linked.length, 1, name)
      assert.equal(linked[0].sourceValue ?? linked[0].value, name)
      const row = text.slice(0, linked[0].at).split('\n').length - 1
      assert.equal(lines[row], source.slice(0, original).split('\n').length, name)
    }
  }
}

module.exports = checkScalarCleanup
module.exports.scalars = scalars
