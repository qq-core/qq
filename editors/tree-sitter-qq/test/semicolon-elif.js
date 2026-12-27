const assert = require('node:assert/strict')
const fs = require('node:fs')
const path = require('node:path')
const { parse, query, withParser, output } = require('./parser-cli')

const source = [
  'prefix(k uint) uint:',
  ' if k==0 { return 0 }; elif_count=k+1',
  ' elif_count',
  'choose(k uint) uint:',
  ' if k==0 { return 0 }; elif k==1 { return 1 };\telif k==2: return 2',
  ' 3',
  'inline(k uint) uint:',
  ' if k==0: return 0; elif k==1: return 1; elif k==2: return 2',
  ' 3',
  'newline(k uint) uint:',
  ' if k==0 { return 0 }',
  ' elif k==1 { return 1 }',
  ' 2',
  'commented(k uint) uint:',
  ' if k==0 { return 0 }; // keep the branch together',
  ' elif k==1 { return 1 }',
  ' 2',
  'commented_prefix(k uint) uint:',
  ' if k==0 { return 0 }; // this starts a local name',
  ' elif_count=k+1',
  ' elif_count',
  '',
].join('\n')

module.exports = function checkElif(parser, file) {
  fs.writeFileSync(file, source)
  const tree = output(parse(parser, [file]))
  assert.doesNotMatch(tree, /\b(ERROR|MISSING)\b/)
  const highlights = output(query(parser, path.join(parser.root, 'queries', 'highlights.scm'), [file]))
  const captures = highlights.match(/keyword\.control[^\n]*text: `elif`/g) || []
  assert.equal(captures.length, 6, highlights)
  console.log('semicolon and newline elif clauses parse and highlight')
}

if (require.main === module) withParser(module.exports)
