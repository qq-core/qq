# qq for Sublime Text 4

Choose **Preferences → Browse Packages**. Copy this directory there as `LSP-qq`, including `.python-version`.

Restart Sublime Text and open a `.qq` file. Highlighting, comments, icons and indentation work on their own.

## Run a file

Put `qq` on Sublime Text's `PATH`. Save the file and choose **Tools → Build** to run it.

**Build With** also offers **Test**, **Check** and **Build release**. Press F4 to jump to the next diagnostic.

## Edit and debug

Install **LSP** 2.11 or newer with Package Control and restart Sublime Text.

`qq lsp` starts automatically for completion, hover, definitions, references, rename, diagnostics and formatting.

For debugging, install **Debugger**, restart Sublime Text and [set up `qq dap`](../README.md#debug-a-program).

Save your project and choose **Debugger: Add Configuration** → **qq** → **qq current file**.

Switch to your saved source and set a breakpoint. The [template](qq.sublime-project) expands `${file}` at launch.

You can also set `args`, `cwd` or an exact `test` name. Relative `cwd` paths start in the saved file's directory.

## Check highlighting

Open [syntax_test_qq.qq](syntax_test_qq.qq) and choose **Tools → Build With → Syntax Tests**.
