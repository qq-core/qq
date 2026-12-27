# Tree-sitter for qq

The grammar builds a syntax tree as you edit. Use `qq check` for type errors and ownership diagnostics.

## Build and test

Run `npm ci` and `npm test` here. The tests generate the parser, check the corpus and exercise the scanner and editor queries.

To inspect a file, run `npx tree-sitter parse --grammar-path . path/to/file.qq`. Check the compiler and standard library from this directory with the command below.

```sh
npx tree-sitter parse --grammar-path . -qs ../../selfhost/src/*.qq ../../std/*.qq
```

## Editor queries

Edit the files in [queries](queries). They cover highlighting, symbols, brackets, indentation, folds, locals, text objects and runnable functions and tests.

Zed and Neovim use copies of these files. [Refresh both](../README.md#update-the-packages) after a query change.

The scanner handles indentation, braced blocks, semicolon-separated `elif` clauses, type arguments, membership lists and nested braces in formatted strings.
