# Tree-sitter for qq

The grammar builds a syntax tree as you edit. Use `qq check` for type errors and ownership diagnostics.

## Build and test

The npm package includes the generated parser. Use a C compiler and the [Tree-sitter CLI][cli] version in [package.json](package.json) under `devDependencies`.

On Linux, run `tree-sitter build -o qq.so` in the unpacked `package` directory.

To build from source, install Node.js and a C compiler. From the root of a [qq checkout](https://github.com/qq-core/qq), run these commands.

```sh
cd editors/tree-sitter-qq
npm ci
npm test
```

The tests generate the parser, check the corpus, scanner and editor queries, then parse every `.qq` file in `selfhost/src` and `std`.

To see the syntax tree for a single file, use the local CLI.

```sh
npx tree-sitter parse --grammar-path . ../../examples/latency/main.qq
```

## Editor queries

Edit the files in [queries](queries). They cover highlighting, symbols, brackets, indentation, folds, locals, text objects and runnable functions and tests.

Zed and Neovim use copies of these files. [Refresh both](https://github.com/qq-core/qq/blob/main/editors/README.md#update-the-packages) after a query change.

In `struct Point: x y uint`, both `x` and `y` are field names. In `struct Options: readonly bool`, `readonly` is the field name.

Use parentheses to return a fallible function. In `make() (fn() uint!empty)`, the callback can fail. In `make() fn() uint!empty`, `make` can fail.

The scanner handles indentation, braced blocks, semicolon-separated `elif` clauses, type arguments, membership lists and nested braces in formatted strings.

[cli]: https://github.com/tree-sitter/tree-sitter/releases
