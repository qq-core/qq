# Debug a qq program

Start with a source file. The compiler builds a temporary native program with `-g -O0` and maps breakpoints back to your `.qq` files.

## Setup

On Linux, install `lldb-dap` or GDB 14 or newer with Python and DAP support. Run `qq help dap` to check your compiler.

The default build uses Clang. On Linux x86-64, AArch64 or RISC-V 64, you can [build without Clang](#inspect-a-direct-linux-build).

For F5, [build the VS Code extension](../editors/vscode/README.md#build-from-source) from the same checkout as a compiler with `qq dap`.

The extension includes the value printers. Open a file in a trusted workspace and press F5.

In another editor, register `qq` as a debug adapter with `dap` as its first argument. The editor sends Debug Adapter Protocol messages over standard input and output.

Use `qq dap --adapter gdb` or `qq dap --adapter lldb` to choose a debugger. The default looks for `lldb-dap` first and prefers GDB to `lldb-dap-18`.

Some LLDB 18 builds abort on disconnect. If you see that, switch to GDB or a newer LLDB.

If `qq help dap` reports `unknown command 'dap'`, [try the example in GDB](#use-gdb-in-a-terminal). The Linux x86-64 SDK for qq 0.8.21 has no debug adapter. Its direct Linux builds record source lines but omit variable locations.

## Stop inside a function

Open [examples/latency](../examples/latency/) from the qq repository in your editor. Set a breakpoint on `line=str.buf_new()` in `report.qq`. Launch `main.qq` with the configuration below. You’ll stop in `summarize` before it reads the first request.

In VS Code, put this entry in the `configurations` array of `.vscode/launch.json`.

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

In the `/checkout` demo, stop in `report.qq` and add `recent.len` to Watch. You’ll see `4096`. Continue to the end of the demo. The report says `matched=5`. Why the difference?

`recent.len` tells you how many timings the slice can hold. In `main.qq`, `recent uint[WINDOW]` makes room for 4,096 timings. Only five requests match `/checkout`. The test uses `recent uint[25]`, so the same watch shows `25` on the first call.

Expand vectors and slices to see elements. Maps show live entries. Look for `none` or `some(42)` on optionals and the active variant on enums, such as `Item.Pair(-7, "leaf")`.

The printers preview up to 1,024 bytes of a string and 256 entries of a collection. Targets with a different C enum layout can show numeric tags.

Watches use the native debugger’s expression syntax. If a local name repeats or conflicts with a C name, use the name shown in Variables.

For a source build, keep `bin/qq` beside the matching `editors/` tree. You can also pass the absolute path to the printer directory with `qq dap --formatters DIR`.

## Use GDB in a terminal

With Clang and GDB installed, run these commands from [examples/latency](../examples/latency/) in your copy of the qq repository.

```sh
qq build -g -O0 -t native -o app main.qq
gdb -q ./app
```

At the GDB prompt, stop on the same line and look at the arguments to `summarize`.

```gdb
break report.qq:30
run --demo /checkout
info args
```

Find the slice with `len = 4096`. If GDB calls it `recent`, type `print recent.len`. With the Linux x86-64 SDK for qq 0.8.21 you’ll see `qqv_1`, so type `print qqv_1.len`. Both print `$1 = 4096`. Type `continue` to see the report, then `quit` to leave GDB.

## Read a string in GDB or LLDB

Look at the last argument in `info args`. Notice the pointer and `len = 9`. Let’s read those nine bytes as a string.

From `examples/latency` in a trusted checkout, start GDB with its value printer.

```sh
gdb -q -iex 'source ../../editors/vscode/qq_gdb.py' ./app
```

If you prefer LLDB, load its printer instead.

```sh
lldb -o 'command script import ../../editors/vscode/qq_lldb.py' ./app
```

The last parameter of `summarize` is `endpoint`. If you built `app` with the Linux x86-64 SDK for qq 0.8.21, the debugger calls it `qqv_2`. Use that name in step 3.

1. In either debugger, type `b report.qq:30` to set the same breakpoint as before.
2. Type `run --demo /checkout`.
3. In GDB, type `print endpoint`. In LLDB, type `frame variable endpoint`. Both show `"/checkout"`.
4. Type `continue` to see the report, then `quit`.

## Inspect a direct Linux build

Add `"direct": true` to the launch configuration to build a program or one test without Clang. Use `cwd` if the program needs a different working directory.

To debug from the command line, run `qq build -g -O0 -t x86_64-linux -o app main.qq` and open `app` in GDB or LLDB. On AArch64 or RISC-V, use `aarch64-linux` or `riscv64-linux`.

Inspect parameters and locals declared in the outer block of a function. Step past a declaration to see its value.

The same printers handle strings, vectors, slices, maps, optionals and enums. Optimised direct builds omit variable locations.
