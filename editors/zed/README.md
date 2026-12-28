# qq for Zed

Open a `.qq` file for highlighting, one-space indentation, an outline and run buttons. In a trusted project Zed finds `qq` on PATH and starts `qq lsp`.

## Build from source

[Install qq](https://qq-lang.com/install/), Python 3, the [Tree-sitter CLI](https://github.com/tree-sitter/tree-sitter/releases) and Node.js.

Get [wit-bindgen](https://github.com/bytecodealliance/wit-bindgen/releases) and the [WASI SDK](https://github.com/WebAssembly/wasi-sdk/releases).

Put `tree-sitter` and `wit-bindgen` on PATH. From the repository root, run the following with the path to your SDK.

```sh
python3 editors/zed/build.py --sdk /path/to/wasi-sdk
```

The build uses the [grammar][grammar] and file icons in this checkout. It downloads and verifies the interface for Zed's extension API.

For an offline build, pass `--wit /path/to/zed/crates/extension_api/wit/since_v0.6.0` from Zed 1.33.0.

Tested on Linux with Zed 1.33.0, Tree-sitter 0.27.3, wit-bindgen 0.64.1 and WASI SDK 35.

## Install

Quit Zed. If there's already a `qq` folder at the path below, move it out of `installed`. Copy the built `editors/zed/dist/qq` folder into `installed`.

| System | Default destination for the bundle |
| --- | --- |
| Linux | `~/.local/share/zed/extensions/installed/qq` |
| macOS | `~/Library/Application Support/Zed/extensions/installed/qq` |
| Windows | `%LOCALAPPDATA%\Zed\extensions\installed\qq` |

Check that `extension.toml` and `extension.wasm` sit directly inside `installed/qq`. Restart Zed. Choose **qq Dark** or **qq Light** in the icon theme picker for file icons.

### If Zed can't find qq

With `"load_direnv": "disabled"`, Zed 1.33 skips the shell environment for your project.

In Zed's settings, give the language server and debugger the full path to `qq`. Replace both paths below.

```json
{
  "lsp": { "qq": { "binary": { "path": "/path/to/qq", "arguments": ["lsp"] } } },
  "dap": { "qq": { "binary": "/path/to/qq" } }
}
```

Run, Test and Check still use the `qq` on your task's PATH.

## Edit and run

Open [examples/latency/main.qq][example]. Hover over a call or jump to its definition. The compiler handles completion, rename, diagnostics and formatting.

Save the file. Click beside `main` to run it or beside a test to run the file's tests. The task picker also offers `qq check`.

## Debug

[Set up `qq dap`][debug] on a POSIX host and check that Zed can find `qq` on PATH.

Add this entry to `.zed/debug.json` in your project.

```json
[
  { "label": "Debug qq", "adapter": "qq", "request": "launch", "program": "$ZED_FILE" }
]
```

Open the saved source, set a breakpoint and choose **Debug qq** in the debugger. Use `args` to pass arguments.

To debug one test, set `test` to its exact name or `testLine` to the line where it starts. Line numbers start at 1.

If two tests start on the same line, add `testColumn`. Count UTF-8 bytes from 1 to the first letter of `test`.

Set `"stopOnEntry": true` to pause when `main` or the selected test begins.

Zed 1.33 can miss a breakpoint just after that pause. If the frame list stays empty, remove `stopOnEntry` and restart.

To [build without Clang on Linux][debug], add `"direct": true` to the same entry.

[debug]: https://github.com/qq-core/qq/blob/main/editors/README.md#debug-a-program
[example]: https://github.com/qq-core/qq/blob/main/examples/latency/main.qq
[grammar]: https://github.com/qq-core/qq/tree/main/editors/tree-sitter-qq
