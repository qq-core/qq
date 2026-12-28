# qq for Sublime Text 4

Choose **Preferences → Browse Packages**. Copy this directory there as `LSP-qq`, including `.python-version`.

Restart Sublime Text and open a `.qq` file. Highlighting, comments, icons and indentation work on their own.

## Run a file

Put `qq` on Sublime Text's `PATH`. Save the file and choose **Tools → Build** to run it.

**Build With** also offers **Test**, **Check** and **Build release**. Press F4 to jump to the next diagnostic.

## Edit and debug

Install **LSP** 2.11 or newer with Package Control and restart Sublime Text.

`qq lsp` starts automatically for completion, hover, definitions, references, rename, diagnostics and formatting.

Install **Debugger** and [set up `qq dap`][debug]. Debugger 0.12.2 needs Sublime Text build 4199 or newer.

Restart Sublime Text after installing, updating or re-enabling Debugger.

Save your project and choose **Debugger: Add Configuration** → **qq** → **qq current file**.

Save the project file again. Choose **Debugger: Add or Select Configuration** → **qq current file**.

Switch back to your source, set a breakpoint and choose **Debugger: Start**.

The [template](qq.sublime-project) expands `${file}` at launch.

Use literal strings in `args`. Debugger 0.12.2 can reuse the first file's path for `${file}` inside an argument list.

Relative `cwd` paths start in the saved file's directory.

To debug one test, set `test` to its exact name or `testLine` to the line where it starts. Line numbers start at 1.

If two tests start on the same line, add `testColumn`. Count UTF-8 bytes from 1 to the first letter of `test`.

Set `"stopOnEntry": true` to pause when `main` or the selected test begins.

To [build without Clang on Linux][debug], add `"direct": true` to the launch configuration.

## Check highlighting

Open [syntax_test_qq.qq](syntax_test_qq.qq) and choose **Tools → Build With → Syntax Tests**.

[debug]: https://github.com/qq-core/qq/blob/main/editors/README.md#debug-a-program
