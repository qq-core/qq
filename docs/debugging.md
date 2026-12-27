# Debug a qq program

Start with a source file. The compiler builds a temporary native program with `-g -O0` and maps breakpoints back to your `.qq` files.

## Setup

On Linux, install Clang and either `lldb-dap` or GDB 14 or newer with Python and DAP support. Run `qq help dap` to check your compiler.

The [VS Code extension](../editors/vscode/README.md#debug-a-file-or-test) includes the value printers. Open a file in a trusted workspace and press F5.

In another editor, register `qq` as a debug adapter with `dap` as its first argument. The editor sends Debug Adapter Protocol messages over standard input and output.

Use `qq dap --adapter gdb` or `qq dap --adapter lldb` to choose a debugger. The default looks for `lldb-dap` first and prefers GDB to `lldb-dap-18`.

Some LLDB 18 builds abort on disconnect. If you see that, switch to GDB or a newer LLDB.

## Stop inside a function

Open [examples/latency](../examples/latency/) and set a breakpoint on `line=str.buf_new()` in `report.qq`. Launch `main.qq` and step through the first request.

Here’s a VS Code configuration for that folder. Put it in the `configurations` array of `.vscode/launch.json`.

```json
{
  "type": "qq",
  "request": "launch",
  "name": "Debug checkout requests",
  "program": "${workspaceFolder}/main.qq",
  "args": ["--demo", "/checkout"]
}
```

Other clients can send the same `launch` arguments with an absolute path for `program`. Use `cwd` to set the working directory. For a relative path, start there.

Set `stopOnEntry` to `true` to pause at startup. In VS Code, set `adapter` to `"gdb"` or `"lldb"` to override the default.

## Debug one test

Replace `args` with `"test": "nearest ranks and the slow tail"` to run only that test. Use the full name, including spaces.

The compiler builds the test driver without running it. The debugger starts it after you’ve set your breakpoints.

## Read values

At the breakpoint in `report.qq`, add `recent.len` to Watch. The program shows `4096`. The first call in the test shows `25`.

Expand vectors and slices to see elements. Maps show live entries. Look for `none` or `some(42)` on optionals and the active variant on enums, such as `Item.Pair(-7, "leaf")`.

The printers preview up to 1,024 bytes of a string and 256 entries of a collection. Targets with a different C enum layout can show numeric tags.

Watches use the native debugger’s expression syntax. If a local name repeats or conflicts with a C name, use the name shown in Variables.

For a source build, keep `bin/qq` beside the matching `editors/` tree. You can also pass the absolute path to the printer directory with `qq dap --formatters DIR`.

To debug outside an editor, run `qq build -g -O0 -t native -o app main.qq`. Open `app` in LLDB or GDB and load the script from a trusted copy of qq.

```sh
lldb -o 'command script import /path/to/qq/editors/vscode/qq_lldb.py' ./app
gdb -iex 'source /path/to/qq/editors/vscode/qq_gdb.py' ./app
```

## Inspect a direct Linux build

Run `qq build -g -O0 -t x86_64-linux -o app main.qq` and open `app` in GDB or LLDB. On AArch64 or RISC-V, use `aarch64-linux` or `riscv64-linux`.

These builds skip Clang. Inspect boolean, integer and floating-point parameters and top-level locals. Step past a declaration to see its value.

Use the Clang build for strings, collections and other compound values. Optimized direct builds omit variable locations.
