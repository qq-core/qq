const assert = require('node:assert/strict')

module.exports = function checkImports(read, preview) {
  const check = (imports, duplicate, alias) => {
    for (const newline of ['\n', '\r\n']) {
      const source = ('// π 🛶\n' + imports + '\nrun() uint: ' + alias + '.bump(20)\n').replaceAll('\n', newline)
      const { sites, ...view } = read(source, 2)
      assert.ok(!view.paused && view.mixed, view.text)
      assert.deepEqual(preview(source, 2), view)
      assert.equal(view.text.split('\n').filter(line => line.startsWith(`import * as ${alias} from `)).length, 1, view.text)
      const prefix = '// qq | '
      assert.ok(view.text.split('\n').includes(prefix + duplicate), view.text)
      const start = source.lastIndexOf(duplicate) + duplicate.indexOf('local_ops')
      const at = view.text.indexOf(prefix + duplicate) + prefix.length + duplicate.indexOf('local_ops')
      const token = sites.find(s => s.at === at)
      assert.equal(token?.start, start, view.text)
      assert.equal(token?.value, 'local_ops')
      assert.equal(view.lines[view.text.slice(0, at).split('\n').length - 1], source.slice(0, start).split('\n').length)
    }
  }
  check('import local_ops; import local_ops.*', 'import local_ops.*', 'local_ops')
  check('import local_ops.*\nimport local_ops', 'import local_ops.*', 'local_ops')
  check('import local_ops as api\nimport local_ops as api', 'import local_ops as api', 'api')
  const late = '// 🦉\nfirst() uint:\n 1\npub import std/str: starts_with,ends_with\nlast() uint: 2\n'
  const { sites, ...go } = read(late, 3)
  assert.ok(!go.paused && go.mixed, go.text)
  assert.deepEqual(preview(late, 3), go)
  assert.match(go.text, /\/\/ qq \| pub import std\/str: starts_with,ends_with\n/)
  const link = sites.find(site => site.start === late.indexOf('ends_with'))
  assert.equal(link?.value, 'ends_with')
  assert.equal(go.lines[go.text.slice(0, link.at).split('\n').length - 1], 4)
  for (const style of [2, 3]) {
    const joined = 'const A=1; import std/str: starts_with; enum E<T>: Put(T)\n'
    const { sites: links, ...parts } = read(joined, style)
    assert.deepEqual(preview(joined, style), parts)
    assert.equal(parts.text.split('starts_with').length, 2, parts.text)
    assert.equal(links.filter(s => s.start === joined.indexOf('starts_with')).length, 1)
    assert.ok(parts.text.indexOf('A = 1') < parts.text.indexOf('starts_with'), parts.text)
    assert.ok(parts.text.indexOf('starts_with') < parts.text.indexOf('enum E<T>'), parts.text)
  }
  const marks = '// 🦉\ufeff\nshow() str: "a\\xef\\xbb\\xbf\ufeff"\nlast() uint: 2\n'
  const { sites: tokens, ...escaped } = read(marks, 3)
  assert.deepEqual(preview(marks, 3), escaped)
  assert.ok(!escaped.text.includes('\ufeff'), escaped.text)
  const literal = tokens.find(site => site.start === marks.indexOf('"'))
  assert.equal(literal?.value, '"a\\ufeff\\ufeff"')
  assert.equal(tokens.find(site => site.start === marks.indexOf('last'))?.value, 'last')
  const inner = String.raw`show() Buf uses alloc: f"{"\xef\xbb\xbf"}"` + '\n'
  const nested = read(inner, 3)
  assert.equal(nested.sites.find(site => site.start === inner.indexOf('{"') + 1)?.value, '"\\ufeff"')
  const distinct = read('import local_ops as api\nimport local_ops.*\nrun() uint: api.bump(20)\n', 2)
  assert.ok(!distinct.paused && !distinct.mixed, distinct.text)
  assert.match(distinct.text, /import \* as api from "local_ops"/)
  assert.match(distinct.text, /import \* as local_ops from "local_ops"/)
}
