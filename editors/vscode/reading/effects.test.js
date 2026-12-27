const assert = require('node:assert/strict')

const declaration = `/// Effect contracts survive the reading view 🧭
iface Task:
 run(value uint) uint uses io mem
 measure(
  reading uint,
 ) uint uses alloc sync // Caller may allocate
 stable() bool
extern "close" _close(fd i32) i32 uses io mem
extern "getpid" _pid() i32
publish(value uint) uint uses io:
 print_u(value)
 value
`

module.exports = function checkDeclarationEffects(read, preview, style) {
  const row = (text, at) => text.slice(0, at).split('\n').length
  for (const eol of ['\n', '\r\n']) {
    const source = declaration.replaceAll('\n', eol)
    const { sites, ...view } = read(source, style)
    const { text, lines } = view
    assert.ok(!view.paused && !view.mixed, text)
    assert.deepEqual(preview(source, style), view)
    const lists = [...text.matchAll(/uses (io, mem|alloc, sync|io)/g)]
    assert.deepEqual(lists.map(match => match[1]), ['io, mem', 'alloc, sync', 'io, mem', 'io'], text)
    const notes = [...source.matchAll(/uses ([a-z ]+?)(?= *\/\/|:|\r?\n)/g)]
    assert.equal(notes.length, lists.length)
    for (let i = 0; i < lists.length; i++) {
      const note = notes[i]
      const list = lists[i]
      assert.equal(lines[row(text, list.index) - 1], row(source, note.index))
      for (const name of list[1].split(', ')) {
        const start = note.index + note[0].indexOf(name)
        const hits = sites.filter(site => site.start === start)
        assert.equal(hits.length, 1, name)
        assert.equal(hits[0].at, list.index + list[0].indexOf(name))
        assert.equal(hits[0].sourceValue ?? hits[0].value, name)
      }
    }
    assert.equal(text.split('Caller may allocate').length, 2, text)
    assert.match(text, /external "close"/)
    assert.match(text, /external "getpid"/)
  }
}
