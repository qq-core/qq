# Tree-sitter for qq

The grammar builds a syntax tree as you edit. Use `qq check` for type errors and ownership diagnostics.

## Build and test

The npm package includes the generated parser. With a C compiler and the Tree-sitter CLI, run `tree-sitter build` in the unpacked directory.

To run the tests, open `editors/tree-sitter-qq` in a [qq checkout](https://github.com/qq-core/qq). Run `npm ci` and `npm test`.

The tests generate the parser, check the corpus and exercise the scanner and editor queries. To inspect a file or check the compiler and standard library, run the following.

```sh
npx tree-sitter parse --grammar-path . path/to/file.qq
npx tree-sitter parse --grammar-path . -qs ../../selfhost/src/*.qq ../../std/*.qq
```

## Editor queries

Edit the files in [queries](queries). They cover highlighting, symbols, brackets, indentation, folds, locals, text objects and runnable functions and tests.

Zed and Neovim use copies of these files. [Refresh both](https://github.com/qq-core/qq/blob/main/editors/README.md#update-the-packages) after a query change.

In `struct Point: x y uint`, both `x` and `y` are field names. In `struct Options: readonly bool`, `readonly` is the field name.

Use parentheses to return a fallible function. In `make() (fn() uint!empty)`, the callback can fail. In `make() fn() uint!empty`, `make` can fail.

The scanner handles indentation, braced blocks, semicolon-separated `elif` clauses, type arguments, membership lists and nested braces in formatted strings.
