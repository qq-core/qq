# Edit qq

[Install qq](https://qq-lang.com/install/) and put it on your editor's PATH. Open [examples/latency/main.qq](../examples/latency/main.qq) and jump from a call to its definition.

| Editor | Install | Edit | Run and test | Debug |
| --- | --- | --- | --- | --- |
| [VS Code](vscode/), [Cursor and Windsurf](vscode/#install) | Install the VSIX | TextMate, `qq lsp`, reading pane | Run File, Test File | F5 or Debug Test |
| [Zed](zed/) | Build the local bundle | Tree-sitter and `qq lsp` | Gutter buttons and tasks | Built-in debugger |
| [Neovim](nvim/) | lazy.nvim or `vim.pack` | `qq lsp`, optional Tree-sitter, `:QqView` | `:QqRun`, `:QqTest` | nvim-dap |
| [Sublime Text 4](sublime/) | Copy to `Packages/LSP-qq` | Syntax package and optional LSP client | Build With | Debugger package |
| [Tree-sitter](tree-sitter-qq/) | Generate the parser | Highlighting, navigation and folding queries | Runnable queries | — |

The compiler includes `qq lsp`. Use it for completion, hover, definitions, references, rename, diagnostics and formatting. It can see unsaved edits.

In VS Code, Seti shows the qq mark on `.qq` files. Choose **qq File Icons** to mark `qq.toml` too. This replaces your current file icon theme.

We tested the VSIX on Linux with VS Code 1.151.1, Cursor 3.36.4 and Devin Desktop 3.18.13, the [Windsurf download](https://windsurf.com/download).

For F5 in VS Code, use the compiler and VSIX from the same release. If you use qq 0.8.21, update both.

## Debug a program

Run `qq help dap` to check your compiler. On POSIX, install `lldb-dap` or GDB 14 or newer with Python and DAP support. The default build uses Clang.

Set a breakpoint inside a function and launch the saved `.qq` file. The editor starts [`qq dap`](../docs/debugging.md), which builds a temporary native program.

In `examples/latency/report.qq`, set a line breakpoint on `line=str.buf_new()`. Launch `main.qq` and [watch `recent.len`](../docs/debugging.md#read-values). It should read `4096`.

On Linux x86-64, AArch64 and RISC-V 64, set `direct` to `true` to build without Clang. Use the default build for tests that link C code.

Step past a declaration to inspect a local. If a breakpoint doesn’t bind, start the debugger in the project folder and leave `cwd` unset.

## Update the packages

Edit the [shared queries](tree-sitter-qq/queries/) once. The sync script reads names from `selfhost/src`.

See `lex.qq` and `tok.qq` for keywords, `builtin_names.qq` for builtins and `tys.qq` for scalar types and effects.

The [VS Code manifest](vscode/package.json) sets the editor version. From the repository root, refresh the generated files and check them.

```sh
python3 -B tools/sync_editors.py --sync
python3 -B tools/sync_editors.py --check
python3 -B bench/test_editor_drift.py
```

[Package the VSIX](vscode/#build-from-source) to check the archive too. The release build compares the manifest, syntax and icons with the checkout.
