# Tooling and debugging

The middle field of `a,,c` is empty. Does a function that counts commas see both of them? Let's follow the question from a library search to a breakpoint inside the function.

## Find the operation

```sh
qq find "count occurrences"
qq doc std/str.count
```

[The search](../../selfhost/src/find.qq) matches words in public standard library names, signatures and documentation. Look for the entry in `std/str.qq`. Its signature tells you which string goes first. The documentation tells you what counts as a match.

`count(hay, needle str) uint` counts non-overlapping occurrences of `needle` in `hay`. Two adjacent commas don't overlap. Let's put that observation in a test. Save Listing 3.5a as `row.qq`.

```qq test
import std/str

/// Count the commas in one row.
separators(row str) uint: str.count(row,",")

main() uses io alloc:
 n=separators("a,,c")
 puts(f"{n}")

test "empty middle field":
 assert(separators("a,,c")==2)
```

*Listing 3.5a. Count the commas on either side of an empty field.*

```sh
qq test row.qq
qq run row.qq
qq doc --no-deps row.qq
```

The test passes and the program prints `2`. The last command shows the signature of `separators` with the sentence you wrote above it. The [documentation writer](../../selfhost/src/doc_pages.qq) uses the checked declarations. With `--no-deps` it leaves out the pages for imported modules.

## Format a file without changing it

Try putting two spaces on either side of the `=` on line 7. Save the file and run these commands.

```sh
qq fmt --check row.qq
qq fmt row.qq
```

The first command prints the filename and exits with status 1. The second prints the formatted program. Your extra spaces are still on disk. Run `qq fmt --write row.qq` to replace the file, then repeat the check. It succeeds quietly. All three commands use the same [formatter](../../selfhost/src/cli_fmt.qq).

## Read the same file three ways

What if you're used to reading a different language? Pick a style you know.

```sh
qq view --style python row.qq
qq view --style js row.qq
qq view --style go row.qq
```

Find the call on line 7 of the original. In the Python view it starts with `n =`, in JavaScript with `const n =` and in Go with `n :=`. Each view keeps the call to `separators`. These are reading aids. Run the original qq file.

Here's a way to see where the [view](../../selfhost/src/view_render.qq) stops. On line 4, change `str.count` to `str.cout` and save. The Python view still prints a call. The parser could read it. Now run `qq check row.qq`.

```text
row.qq:4:31: error[E108]: undefined function 'cout' (try 'count')
```

Looking up the function takes a checker. Put the missing `n` back and check again.

## Ask about a call

You may have noticed `[trust]` beside `count`. Did our program run that trusted code?

```sh
qq safety --json row.qq
```

Compare `root_unsafe_blocks` with `reachable_trust_sites`. The first is zero in our file. The second lists sites the program can reach through calls, including one in [str.count](../../std/str.qq).

Follow that entry to the source. For a single-byte needle, `count` uses a `trust` block in a loop that reads eight bytes at a time. Our row is only four bytes long. It skips the loop and goes straight to the code that checks the remaining bytes one at a time. The report tells you what to inspect. You need the input to tell which path ran.

In a project with a `qq.toml`, run `qq pkg-audit --json` from the project directory to see the capabilities reachable through packages and where they're used. A fresh project can have an empty package report and still call trusted code in the standard library.

## Hover before you save

An editor can start `qq lsp` and talk to it over standard input and output using the Language Server Protocol. Open `row.qq` and hover over the call to `separators` in `main`. Look for the signature and the sentence about commas.

Change all three occurrences of `separators` to `commas` in the editor. Leave the changes unsaved. Hover over the call again. The signature now starts with `commas`. In a terminal, `qq doc --no-deps row.qq` still shows `separators`. Undo the rename before continuing.

The [server](../../selfhost/src/lsp.qq) keeps a version of the open document in memory. It [applies a batch of edits](../../selfhost/src/lsp_sync.qq) before replacing its snapshot. There's a small translation even in a hover request. The editor gives a line and a position in UTF-16 code units. The compiler needs a byte offset into UTF-8 source.

## Stop at the same line twice

On Linux, install Clang and GDB 14 or later with Python and Debug Adapter Protocol support. The [debugging guide](../debugging.md) covers editor setup and LLDB too.

In VS Code with the qq extension, open your own folder containing `row.qq` as a trusted workspace. Set a breakpoint on line 4. With `row.qq` active, press F5. When the debugger stops, look at the argument and the frame below `separators`. The argument is `"a,,c"`. Its caller is `main` on line 7. Continue to the end of the program.

Now add this entry to the `configurations` array in `.vscode/launch.json` and launch it with the same breakpoint.

```json
{
  "type": "qq",
  "request": "launch",
  "name": "Debug the empty field",
  "adapter": "gdb",
  "program": "${workspaceFolder}/row.qq",
  "test": "empty middle field"
}
```

The argument is the same. This time the caller is the assertion on line 11. If a test and a program give you different counts, this is a good place to compare the strings they actually passed.

With GDB selected, the [extension](../../editors/vscode/debug.js) starts `qq dap --adapter gdb` and passes the path to its value printers. The [debug adapter](../../selfhost/src/dap_build.qq) builds a temporary program or a driver for the named test. It leaves execution to the debugger so you can set breakpoints before the first call.

To keep a debug build of the program yourself, run this on Linux.

```sh
qq build -g -O0 -t native -o app row.qq
```

This path goes through C11 and Clang. The [C emitter](../../selfhost/src/cgen.qq) writes `#line` directives to identify the original file and line. That's how you can stop at `row.qq:4` even if the debugger shows a generated name such as `qqv_0` for the argument.

## Find a source line from an address

A profiler often starts at the other end, with an instruction address. On x86-64 Linux, try a direct build and inspect it with GNU Binutils.

```sh
qq build --profile -t x86_64-linux -o row.prof row.qq
nm row.prof
readelf --debug-dump=decodedline row.prof
```

`--profile` enables release mode and keeps symbols and frame pointers on this target. It prepares the executable for a profiler. You still have to collect the profile.

Find `separators` in the output of `nm`. On one build it started at `0x4000f0`. Use the address from your own file in the next command.

```sh
addr2line -f -e row.prof 0x4000f0
```

You should get `separators` and a path ending in `row.qq:4`. Find the same address in the output of `readelf`. The [direct backend](../../selfhost/src/debug_elf.qq) records instruction offsets as it emits code. Its [DWARF line table](../../selfhost/src/dwarf_line.qq) maps ranges of addresses to source lines. A line table is enough for this lookup. It doesn't describe the values of all the local variables.

## Count the work inside a call

This program can finish before a sampling profiler gets its first sample. With Valgrind installed, you can use Callgrind to count instructions instead.

```sh
valgrind --tool=callgrind --callgrind-out-file=row.calls ./row.prof
callgrind_annotate --auto=no --inclusive=no --threshold=100 row.calls
callgrind_annotate --auto=no --inclusive=yes --threshold=100 row.calls
```

Look up `separators` in both reports. If you see only addresses, match the address you found with `nm`. The first report counts instructions in the function itself. The second includes work done by the functions it called.

With qq 0.8.21 and Valgrind 3.22 on x86-64 Linux, `separators` accounted for 15 instructions of its own and 95 including the call to `str.count`.

```svg diagram
<svg viewBox="0 0 426 122">
  <title>How the 95 instructions in one call to separators divide between two functions</title>
  <desc>The top bar includes the whole call. The bottom bar splits it into 15 instructions in separators itself and 80 in str.count.</desc>
  <rect class="node" x="4" y="4" width="418" height="46" rx="6"/>
  <text class="label" x="213" y="33" text-anchor="middle">separators including calls · 95</text>
  <rect class="accent" x="4" y="56" width="66" height="62" rx="6"/>
  <text class="label" x="37" y="82" text-anchor="middle">Self</text>
  <text class="note" x="37" y="104" text-anchor="middle">15</text>
  <rect class="node" x="70" y="56" width="352" height="62" rx="6"/>
  <text class="label" x="246" y="82" text-anchor="middle">str.count</text>
  <text class="note" x="246" y="104" text-anchor="middle">80</text>
</svg>
```

The difference, 80, is the count for `str.count` on this input. Adding 80 to 95 would count the same work twice.

Instruction counts don't tell you how long each instruction took. For a speed comparison, run the program outside the profiler on representative input and check that the output still agrees.

## Rules

- Use `qq view` to read unfamiliar syntax and `qq check` to check the calls.
- Save the version you want to debug. A hover can see unsaved text.
- Match addresses to the exact executable you profiled.
- Check whether a profile includes callees before adding up counts.

## Summary

You reached line 4 of `row.qq` three ways, from `main`, from a test and from an instruction address. Each told you something different about the same call. In Part IV we'll put these tools to work in larger programs.
