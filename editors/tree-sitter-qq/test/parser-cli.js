const fs = require('node:fs')
const os = require('node:os')
const path = require('node:path')
const { spawnSync } = require('node:child_process')

function treeSitterCli() {
  if (process.env.QQ_TREE_SITTER_CLI) return process.env.QQ_TREE_SITTER_CLI
  return path.join(
    path.dirname(require.resolve('tree-sitter-cli/cli.js')),
    process.platform === 'win32' ? 'tree-sitter.exe' : 'tree-sitter',
  )
}

function run(parser, command, args) {
  return spawnSync(parser.cli, [command, '--lib-path', parser.library,
    '--lang-name', 'qq', ...args], {
    cwd: parser.root,
    // Corpus tests look up qq in the library directory even with --lib-path.
    env: { ...process.env, TREE_SITTER_LIBDIR: path.dirname(parser.library) },
    encoding: 'utf8',
    maxBuffer: 8 * 1024 * 1024,
  })
}

function output(result) {
  if (result.error) throw result.error
  if (result.status !== 0) throw new Error(result.stdout + result.stderr)
  return result.stdout
}

function withParser(callback) {
  const root = path.resolve(__dirname, '..')
  const cli = treeSitterCli()
  const temp = fs.mkdtempSync(path.join(os.tmpdir(), 'tree-sitter-qq-'))
  const suffix = process.platform === 'win32' ? '.dll' :
    process.platform === 'darwin' ? '.dylib' : '.so'
  const parser = { cli, root, library: path.join(temp, `qq${suffix}`) }

  try {
    const build = spawnSync(cli, ['build', '--output', parser.library, root], {
      cwd: root,
      encoding: 'utf8',
      maxBuffer: 8 * 1024 * 1024,
    })
    output(build)
    return callback(parser, path.join(temp, 'input.qq'))
  } finally {
    fs.rmSync(temp, { recursive: true, force: true })
  }
}

module.exports = {
  withParser,
  output,
  corpus: parser => run(parser, 'test', []),
  parse: (parser, files) => run(parser, 'parse', files),
  query: (parser, queryPath, files) => run(parser, 'query', [queryPath, ...files]),
}
