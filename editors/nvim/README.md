# qq for Neovim

[Install qq](https://qq-lang.com/install/) on your PATH. Open a `.qq` file in Neovim 0.11 or later. You get one-space indentation, file commands and `qq lsp`.

## Install

Copy this directory to `pack/local/start/qq` inside your Neovim configuration directory. Find that directory with `:echo stdpath('config')`.

For lazy.nvim, point this spec at your checkout.

```lua
{ dir = vim.fn.expand('~/src/qq/editors/nvim'), name = 'qq', lazy = false }
```

For `vim.pack` on Neovim 0.12 or later, load the plugin from the qq repository.

```lua
vim.pack.add({ 'https://github.com/qq-core/qq' }, {
  load = function(plugin)
    vim.opt.runtimepath:prepend(plugin.path .. '/editors/nvim')
    vim.cmd('runtime ftdetect/qq.lua')
  end,
})
```

No setup call is required. To pick a different executable or manage the language server yourself, set options before opening a file.

```lua
require('qq').setup({ cmd = '/opt/qq/bin/qq', lsp = false })
```

Set `dap` or `treesitter` to `false` to turn either off.

## Try it

Open [examples/latency/main.qq][example]. Press `K` on `summarize` for hover, `grr` for references or `grn` to rename it.

Use `Ctrl-X Ctrl-O` in insert mode for completion and `:lua vim.lsp.buf.definition()` to jump to a definition.

| Command | Result |
| --- | --- |
| `:QqRun --demo /checkout` | Run the file in a terminal and pass the two arguments to the program. |
| `:QqTest [filter]` | Run the tests in the file. A filter matches part of a test name. |
| `:QqCheck` | Put diagnostics in the window's location list. |
| `:QqFmt` | Format the buffer without writing it. |
| `:QqView [python\|js\|go]` | Open a read-only split. Python is the default. Press `q` to close it. |

Save before running a command. With `qq lsp` attached, `:QqFmt` also formats unsaved edits. If the file doesn’t parse, the server leaves it unchanged.

Use `:saveas path/to/main.qq` to switch projects. If you rename the buffer with `:file`, follow it with `:write`.

## Debugging

Install [nvim-dap](https://github.com/mfussenegger/nvim-dap) and [set up `qq dap`][debug]. Your existing adapter and launch settings take precedence.

Set a breakpoint with `:lua require('dap').toggle_breakpoint()`, then run `:lua require('dap').continue()`.

To pause at the start of a test, save the file and move the cursor to the first `t` in its `test` declaration.

```vim
:lua require('dap').run(vim.tbl_extend('force', require('dap').configurations.qq[1], { testLine = vim.fn.line('.'), testColumn = vim.fn.col('.'), stopOnEntry = true }))
```

`vim.fn.col('.')` counts bytes from 1, so this also selects the right test when two start on the same line.

To [build without Clang on Linux][debug], copy the first qq launch configuration. This keeps the project directory and leaves your defaults unchanged.

```vim
:lua require('dap').run(vim.tbl_extend('force', require('dap').configurations.qq[1], { direct = true }))
```

## Highlighting and folding

Build the [Tree-sitter parser][grammar] from the same checkout with the Tree-sitter CLI and a C compiler. On Linux or macOS, run this from the repository root.

```sh
cd editors/tree-sitter-qq
tree-sitter generate
mkdir -p ~/.config/nvim/parser
tree-sitter build -o ~/.config/nvim/parser/qq.so
```

For Windows x64, add the Windows build of [LLVM MinGW](https://github.com/mstorsjo/llvm-mingw/releases) to PATH.

Use the Tree-sitter CLI from [package.json](../tree-sitter-qq/package.json).

In Command Prompt, run this from the repository root.

```bat
cd editors\tree-sitter-qq
tree-sitter generate --js-runtime native
set "CC=clang"
set "CFLAGS=--target=x86_64-w64-windows-gnu"
if not exist "%LOCALAPPDATA%\nvim\parser" mkdir "%LOCALAPPDATA%\nvim\parser"
tree-sitter build -o "%LOCALAPPDATA%\nvim\parser\qq.dll"
```

If you use a custom configuration directory, put the parser in `parser` under the path from `:echo stdpath('config')`.

Reopen the file for highlighting. To fold blocks, use `:setlocal foldmethod=expr foldexpr=v:lua.vim.treesitter.foldexpr()`.

## Tests

From the repository root, run these with `qq` on PATH. The indentation test also accepts a list of files to check that reindenting them keeps the source intact.

```sh
nvim --headless --clean -l editors/nvim/test/indent.lua
nvim --headless --clean -l editors/nvim/test/lsp.lua
nvim --headless --clean -l editors/nvim/test/commands.lua
```

[debug]: https://github.com/qq-core/qq/blob/main/editors/README.md#debug-a-program
[example]: https://github.com/qq-core/qq/blob/main/examples/latency/main.qq
[grammar]: https://github.com/qq-core/qq/tree/main/editors/tree-sitter-qq
