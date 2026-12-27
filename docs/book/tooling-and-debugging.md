# Tooling and debugging

The middle field of `a,,c` is empty. Does a function that counts commas see both of them? Let's find the function, try it on this row and stop at the call in a debugger. At the end we'll measure how much work the call did.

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

## Preview a formatting change

Try putting two spaces on either side of the `=` on line 7. Save the file. Which of these commands do you think will remove the spaces from your file?

```sh
qq fmt --check row.qq
qq fmt row.qq
```

1. `qq fmt --check row.qq` prints the filename and exits with status 1. You can use that status to stop a build when a file needs formatting.
2. `qq fmt row.qq` prints the formatted program. Open the file again. Your extra spaces are still there.
3. Run `qq fmt --write row.qq` to save the formatted version. Repeat the check. It succeeds quietly.

All three commands use the same [formatter](../../selfhost/src/cli_fmt.qq). You get to choose what to do with the result.

## Read the same file three ways

What if you're used to reading a different language? Pick a style you know.

```sh
qq view --style python row.qq
qq view --style js row.qq
qq view --style go row.qq
```

Find the call on line 7 of the original. In the Python view it starts with `n =`, in JavaScript with `const n =` and in Go with `n :=`. Each view keeps the call to `separators`. These are reading aids. Run the original qq file.

## Find a call the parser accepts

Suppose you've mistyped the name of the function. Will the [view](../../selfhost/src/view_render.qq) catch it? Let's try the call on its own. Keep `row.qq` for later and save Listing 3.5b as `typo.qq`.

```qq expect-error: E108
import std/str

main() uses io:
 print_u(str.cout("a,,c",","))
```

*Listing 3.5b. Leave one letter out of the function name.*

Run `qq view --style python typo.qq`. You'll see a call to `str.cout`. The parser can read that call. Now run `qq check typo.qq`.

```text
typo.qq:4:14: error[E108]: undefined function 'cout' (try 'count')
```

The checker looks up `cout` in `std/str` and can't find it. Notice the suggestion at the end of the message. It matches the name we found with `qq find`. Let's put the missing `n` back.

```qq run
import std/str

main() uses io:
 print_u(str.count("a,,c",","))
```

*Listing 3.5c. Call the function we found in the library.*

With this change, `qq check typo.qq` succeeds and `qq run typo.qq` prints `2`. Let's return to `row.qq` and look inside that call.

## See which code a call can reach

You may have noticed `[trust]` beside `count`. Did our program run that trusted code?

```sh
qq safety --json row.qq
```

Compare `root_unsafe_blocks` with `reachable_trust_sites`. The first is zero in our file. The second lists sites the program can reach through calls, including one in [str.count](../../std/str.qq).

Follow that entry to the source. For a single-byte needle, `count` uses a `trust` block in a loop that reads eight bytes at a time. Look at the loop condition, `hay.len-i>=8`. At the start, `i` is zero.

- With `"a,,c"`, there are only four bytes. We skip the loop and count one byte at a time.
- With `"abcd,,fg"`, there are exactly eight bytes. We go through the loop once.

Try the longer row on line 7 of `row.qq`. Run `qq run row.qq` and `qq safety --json row.qq` again. You get the same count and the same entry for `str.count`. The report tells you which code you can reach. The input determines which code you run. Put `"a,,c"` back and save the file.

In a project with a `qq.toml`, you can also ask which capabilities your dependencies need. Try `qq pkg-audit --help`. If your compiler recognises the command, run `qq pkg-audit --json` from the project directory. A fresh project can have an empty package report and still call trusted code in the standard library.

## Hover before you save

An editor can start `qq lsp` and talk to it over standard input and output using the Language Server Protocol. Open `row.qq` and hover over the call to `separators` in `main`. Look for the signature and the sentence about commas.

If your editor saves files automatically, turn that off for a moment. Change all three occurrences of `separators` to `commas` in the editor. Leave the changes unsaved. Hover over the call again. The signature now starts with `commas`. In a terminal, `qq doc --no-deps row.qq` still shows `separators`. Undo the rename and restore your usual save setting before continuing.

The [server](../../selfhost/src/lsp.qq) keeps a version of the open document in memory. It [applies a batch of edits](../../selfhost/src/lsp_sync.qq) before replacing its snapshot. There's a small translation even in a hover request. The editor gives a line and a position in UTF-16 code units. The compiler needs a byte offset into UTF-8 source.

## Stop at the same line twice

On Linux, install Clang and GDB 14 or later with Python and Debug Adapter Protocol support. Run `qq dap --help`. If you see `unknown command`, you can [use GDB directly](#follow-the-return-value). The [debugging guide](../debugging.md) covers editor setup and LLDB too.

Look back at Listing 3.5a. Both `main` and the test call `separators`. If you stop inside that function, how can you tell who called it?

1. In VS Code with the qq extension, open your own folder containing `row.qq` as a trusted workspace. Click beside line 4 to set a breakpoint.
2. With `row.qq` active, press F5. When the debugger stops, look at the argument to `separators`. It's `"a,,c"`.
3. In the call stack, select the frame just below `separators`. A frame represents one call that's still in progress. This one takes you back to `main` on line 7. Continue to the end of the program.

Now let's run just the test. If you don't have a `.vscode/launch.json` file, open the Run and Debug view and choose **create a launch.json file**. Add this entry to the `configurations` array and launch it with the same breakpoint.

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

The argument is the same. Select the caller's frame again. This time you're at the assertion on line 11. If a test and a program give you different counts, this is a good place to compare the strings they actually passed.

With GDB selected, the [extension](../../editors/vscode/debug.js) starts `qq dap --adapter gdb` and passes the path to its value printers. The [debug adapter](../../selfhost/src/dap_build.qq) builds a temporary program or a driver for the named test. It leaves execution to the debugger so you can set breakpoints before the first call.

## Follow the return value

What did `separators` return? Let's find out with GDB in a terminal. First, build the program on Linux.

```sh
qq build -g -O0 -t native -o app row.qq
```

This path goes through C11 and Clang. The [C emitter](../../selfhost/src/cgen.qq) writes `#line` directives to identify the original file and line. That's how you can stop at `row.qq:4` even though Clang compiled a C file.

Start GDB with `gdb -q ./app`. At its prompt, type `break row.qq:4`, then `run`. When GDB stops in `separators`, type `finish`. GDB runs until the function returns. Look for `Value returned is $1 = 2`. Type `continue`, then `quit`.

## Inspect a local variable

Can we see the same value in the caller? On x86-64 Linux we can ask the direct backend to record where it stores `n`. If you're using the 0.8.21 release, stay with `finish` above. Its direct backend records line numbers but leaves out local variable locations.

```sh
qq build -g -O0 -t x86_64-linux -o row.direct row.qq
gdb -q ./row.direct
```

At the GDB prompt, try these steps.

1. Type `break row.qq:8`, then `run`. Why line 8? We want to stop just after the assignment to `n` on line 7.
2. Type `print n`. You should see `$1 = 2`. GDB gives the result a number so you can refer to it again.
3. Type `continue`. The program prints `2` and exits. Type `quit` to leave GDB.

For this build the [debug information](../../selfhost/src/dap_dwarf.qq) tells GDB where to find `n`. Use the Clang build above when you want to inspect a string such as `row` or a collection.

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

You should get `separators` and a path ending in `row.qq:4`. Find the same address in the output of `readelf`. The [direct backend](../../selfhost/src/debug_elf.qq) records instruction offsets as it emits code. Its [DWARF line table](../../selfhost/src/dwarf_line.qq) maps ranges of addresses to source lines. That's enough for this lookup. The optimised direct build leaves out the variable locations we used to inspect `n`.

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

Try subtracting the first count from the second. The difference, 80, is the count for `str.count` on this input. Adding 80 to 95 would count the same work twice.

Instruction counts don't tell you how long each instruction took. For a speed comparison, run the program outside the profiler on representative input and check that the output still agrees.

## Rules

- Use `qq view` to read unfamiliar syntax and `qq check` to check the calls.
- Save the version you want to debug. A hover can see unsaved text.
- Match addresses to the exact executable you profiled.
- Check whether a profile includes callees before adding up counts.

## Summary

You reached line 4 of `row.qq` three ways, from `main`, from a test and from an instruction address. Each told you something different about the same call. In Part IV we'll put these tools to work in larger programs.
