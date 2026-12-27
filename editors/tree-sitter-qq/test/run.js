const { corpus, output, withParser } = require('./parser-cli')

// Compile the freshly generated parser once, including for corpus and tag tests.
withParser((parser, file) => {
  if (process.argv[2] !== 'syntax') {
    process.stdout.write(output(corpus(parser)))
    require('./deep-indent')(parser, file)
  }
  require('./semicolon-elif')(parser, file)
  require('./scanner-regressions')(parser, file)
})
