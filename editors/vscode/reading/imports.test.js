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
  const distinct = read('import local_ops as api\nimport local_ops.*\nrun() uint: api.bump(20)\n', 2)
  assert.ok(!distinct.paused && !distinct.mixed, distinct.text)
  assert.match(distinct.text, /import \* as api from "local_ops"/)
  assert.match(distinct.text, /import \* as local_ops from "local_ops"/)
}
