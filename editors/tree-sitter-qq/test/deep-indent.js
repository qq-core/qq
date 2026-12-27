const assert = require('node:assert/strict')
const fs = require('node:fs')
const { parse, withParser, output } = require('./parser-cli')

module.exports = function checkDepth(parser, file) {
  let source = 'main() uint:\n'
  for (let depth = 1; depth < 512; depth++) {
    source += `${' '.repeat(depth * 4)}if true:\n`
  }
  source += `${' '.repeat(512 * 4)}true\n`
  fs.writeFileSync(file, source)
  const tree = output(parse(parser, [file]))
  assert.match(tree, /\(source_file/)
  assert.equal((tree.match(/\(if_expression\b/g) || []).length, 511)
  assert.doesNotMatch(tree, /\b(ERROR|MISSING)\b/)
  console.log('512 indentation levels parsed')
}

if (require.main === module) withParser(module.exports)
