# Tooling and debugging

The middle field of `a,,c` is empty. Does a function that counts commas see both of them? Let's find the function, try it on this row and stop at the call in a debugger. At the end we'll measure how much work the call did.

## Find the operation

```sh
qq find "count occurrences"
qq doc std/str.count
```

[The search](../../selfhost/src/find.qq) matches words in public standard library names, signatures and documentation. You may see more than one `count`. Look for the entry in `std/str.qq`. The second command asks about that function by name. Here's the first line of the reply.

```text
Signature: count(hay, needle str) uint [trust]
```

The first argument is the string to search. The second is the string to look for. The documentation says `count` finds non-overlapping matches. Two adjacent commas share no bytes. Let's put that observation in a test. Save Listing 3.5a as `row.qq` in an empty directory.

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

Try putting two spaces on either side of the `=` on line 7, the line that assigns to `n`. Save the file. Which command will change it on disk? Try these one at a time.

```sh
qq fmt --check row.qq
qq fmt row.qq
qq fmt --write row.qq
qq fmt --check row.qq
```

1. `qq fmt --check row.qq` prints the filename and exits with status 1. You can use that status to stop a build when a file needs formatting.
2. `qq fmt row.qq` prints the formatted program. Open the file again. Your extra spaces are still there.
3. `qq fmt --write row.qq` saves the formatted version. Open the file once more. The extra spaces are gone.
4. The last check succeeds quietly.

Each command uses the same [formatter](../../selfhost/src/cli_fmt.qq). You get to choose what to do with the result.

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

Replace `typo.qq` with Listing 3.5c. Now `qq check typo.qq` succeeds and `qq run typo.qq` prints `2`. Let's return to `row.qq` and look inside that call.

## See which code a call can reach

You may have noticed `[trust]` beside `count`. Did our program run that trusted code?

```sh
qq safety --json row.qq
```

Compare `root_unsafe_blocks` with `reachable_trust_sites`. The first is zero in our file. The second lists sites the program can reach through calls, including one in [str.count](../../std/str.qq).

Follow that entry to the source. For a single-byte needle, `count` uses a `trust` block in a loop that reads eight bytes at a time. Look at the loop condition, `hay.len-i>=8`. At the start, `i` is zero.

- With `"a,,c"`, there are only four bytes. We skip the loop and count one byte at a time.
- With `"abcd,,fg"`, there are exactly eight bytes. We go through the loop once.

Change just the string on line 7 of `row.qq` to `"abcd,,fg"`. Run `qq run row.qq` and `qq safety --json row.qq` again. You get the same count and the same entry for `str.count`. The report tells you which code you can reach. The input determines which code you run.

Did we exercise the eight-byte loop in our test? Look at line 11. It still passes `"a,,c"`. Try the longer row there too and run `qq test row.qq`. The same assertion now checks the other path. Restore Listing 3.5a before continuing so our line numbers and inputs agree.

### Check which tools you have

The published v0.8.21 SDK and [the checkout used here](https://github.com/qq-core/qq/tree/960694cbc79b58e93d2a0a7a5c1af8512313bcbb) both print `qq 0.8.21` for `qq --version`. The checkout adds `qq pkg-audit` and `qq dap`. The help for each command tells you what your copy supports.

A *coverage* report tells you which parts of the code ran during a test. Check `qq help test` for `--coverage`. On both versions above, `qq test --coverage row.qq` stops with `qq test: unknown flag --coverage`. In a moment we'll [watch the eight-byte read](#watch-the-eight-byte-read) in the debugger.

If `qq pkg-audit --help` succeeds, you can [check a dependency's permissions](trust-and-auditing.md#check-a-dependency-before-granting-access) with `qq pkg-audit --json` in a project with a `qq.toml`. A project with no package dependencies can print `[]` and still reach the trusted code in `str.count`.

## Hover before you save

An editor can start `qq lsp` and talk to it over standard input and output using the Language Server Protocol. Open `row.qq` and hover over the call to `separators` in `main`. Look for the signature and the sentence about commas.

If your editor saves files automatically, turn that off for a moment. Change all three occurrences of `separators` to `commas` in the editor. Leave the changes unsaved. Hover over the call again. The signature now starts with `commas`. In a terminal, `qq doc --no-deps row.qq` still shows `separators`. Undo the rename and restore your usual save setting before continuing.

The [server](../../selfhost/src/lsp.qq) keeps a version of the open document in memory. It [applies a batch of edits](../../selfhost/src/lsp_sync.qq) before replacing its snapshot. There's a small translation even in a hover request. The editor gives a line and a position in UTF-16 code units. The compiler needs a byte offset into UTF-8 source.

## Stop at the same line twice

On Linux, run `qq dap --help`. If you see `unknown command 'dap'`, go straight to [debugging in a terminal](#follow-the-return-value). The v0.8.21 SDK includes value printers for both GDB and LLDB.

Why might hovers work even when the debug commands are missing? The VS Code extension from the v0.8.21 release uses `qq lsp` for hovers. The one in our checkout adds **qq: Debug File** and **qq: Debug Test**. Both extensions report version `0.2.6`.

To follow along, use the extension built from the same checkout as your compiler. You'll need Clang and either `lldb-dap` or GDB 14 or later with Python and Debug Adapter Protocol support.

In VS Code, open the folder containing `row.qq` as a trusted workspace. With `row.qq` active, look for both commands in the Command Palette. If they're missing, use the terminal steps below or see the [debugging guide](../debugging.md) for setup.

Look back at Listing 3.5a. Both `main` and the test call `separators`. If you stop inside that function, how can you tell who called it?

1. Click beside line 4 to set a breakpoint. Run **qq: Debug File**. When the debugger stops, look at the argument to `separators`. It's `"a,,c"`.
2. In the call stack, select the frame just below `separators`. A frame represents one call that's still in progress. This one takes you back to `main` on line 7.
3. Clear the breakpoint and continue to the end of the program. A single source line can correspond to several places to stop.
4. Set the breakpoint on line 4 again. Put the cursor inside the test and run **qq: Debug Test**. Select the caller's frame. This time you're at the assertion on line 11. Clear the breakpoint and continue.

The argument was the same both times. When a test and a program give you different counts, compare the strings they actually passed.

By default, `qq dap` picks an available debugger. Some builds of LLDB 18 abort when you disconnect. If you see this, use a newer LLDB or select GDB. For example, add this entry to the `configurations` array in `.vscode/launch.json` to run the test with GDB. Use the full test name, including the spaces.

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

With this configuration, the [extension](../../editors/vscode/debug.js) starts `qq dap --adapter gdb` and passes the path to its value printers with `--formatters`. The [debug adapter](../../selfhost/src/dap_build.qq) builds a temporary program or a driver for the named test. It leaves execution to the debugger so you can set breakpoints before the first call.

## Follow the return value

What did `separators` return? Let's find out in a terminal. On Linux, build the saved `row.qq` with Clang and debug information.

```sh
qq build -g -O0 -t native -o app row.qq
```

This path goes through C11 and Clang. The [C emitter](../../selfhost/src/cgen.qq) writes `#line` directives to identify the original file and line. That's how you can stop at `row.qq:4` even though Clang compiled a C file.

A *value printer* turns the address and length of a string into a value you can read, such as `"a,,c"`. Choose GDB or LLDB with Python support. If you used the Linux installer with its default settings, this is where you'll find the printers.

```sh
printers="$HOME/.qq/current/share/qq/debug"
```

If you unpacked the SDK yourself, set `printers` to the absolute path of `share/qq/debug` inside it. In a source checkout, use `editors/vscode` instead. Keep `qq_debug.py` beside `qq_gdb.py` and `qq_lldb.py`.

### With GDB

```sh
gdb -q -iex "source $printers/qq_gdb.py" ./app
```

1. Type `break row.qq:4`, then `run`.
2. Type `info args`. Look for `row = "a,,c"`. With the v0.8.21 SDK the name is `qqv_0`. The value is the same.
3. Type `finish`. GDB runs until `separators` returns to line 7. Look for `Value returned is $1 = 2`.
4. Type `continue` to let the program print `2`, then `quit`.

### With LLDB

Two programs read this command. Your shell fills in `$printers`. Each `\"` passes a quote to LLDB, so it reads the whole path as one argument even if a directory name contains a space.

```sh
lldb -o "command script import \"$printers/qq_lldb.py\"" ./app
```

1. Type `breakpoint set --file row.qq --line 4 --one-shot true`, then `run`. LLDB removes the breakpoint after the first stop.
2. Type `frame variable` and find `"a,,c"` in the argument list.
3. Type `thread step-out`. Look for a return value of `2` and the call on line 7.
4. Type `continue`, then `quit`.

## Watch the eight-byte read

Remember the two rows that both gave us `2`? Let's see which one makes `str.count` call `_u64_le`, the function that reads eight bytes. For this experiment we'll use GDB and the `app` we built with Clang.

1. Start `gdb -q ./app`. To help GDB find `std/str.qq`, type `directory ~/.qq/current` for a default Linux installation. For a checkout or an unpacked SDK, use the directory that contains `std`. For example, if the library is in `../qq tools/std`, type `directory "../qq tools"`.
2. Type `rbreak _u64_le`. This sets a breakpoint by matching part of the function name. Type `run`. With `"a,,c"` the program prints `2` and exits without stopping. Type `quit`.
3. Change only the string on line 7 to `"abcd,,fg"`. Save the file and repeat `qq build -g -O0 -t native -o app row.qq`. Repeat steps 1 and 2 up to `run`. This time GDB stops in `_u64_le`.
4. Type `bt 3` to see the top three frames. Reading from the top, you should find `_u64_le`, `str.count` and `separators`. Type `continue` to see the same `2`, then `quit`.

Restore `"a,,c"` on line 7 and save `row.qq`. We'll use the short row for the rest of the chapter.

## Inspect a local variable

Can we see the same value in the caller? On x86-64 Linux the direct backend in the checkout can record where it stores `n`. The v0.8.21 SDK records line numbers here but leaves out local variable locations. If you're using that SDK, skip to [looking up a source line](#find-a-source-line-from-an-address).

```sh
qq build -g -O0 -t x86_64-linux -o row.direct row.qq
gdb -q ./row.direct
```

At the GDB prompt, try these steps.

1. Type `break row.qq:8`, then `run`. Why line 8? We want to stop just after the assignment to `n` on line 7.
2. Type `print n`. You should see `$1 = 2`. GDB gives the result a number so you can refer to it again.
3. Type `continue`. The program prints `2` and exits. Type `quit` to leave GDB.

The direct backend [reserves a place on the stack](../../selfhost/src/dap_slots.qq) for `n`. The [DWARF debug information](../../selfhost/src/dap_dwarf.qq) tells GDB where to find it once the assignment has stored the value. That's why we set the breakpoint after line 7. Use the Clang build above to inspect a string such as `row` or a collection.

## Find a source line from an address

A profiler often starts at the other end, with an instruction address. On x86-64 Linux, try a direct build and inspect it with GNU Binutils.

```sh
qq build --profile -t x86_64-linux -o row.prof row.qq
nm row.prof
readelf --debug-dump=decodedline row.prof
```

`qq build --profile` enables release mode and keeps symbols and frame pointers on this target. It prepares the executable for a profiler. We haven't run `row.prof` yet, so we haven't measured anything.

Does `qq profile` collect the measurements? On the v0.8.21 SDK and the checkout above, `qq help profile` reports `qq help: unknown command 'profile'`. We'll use Callgrind to collect the counts.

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

Look for the column labelled `Ir` in each report. It counts instructions executed. If the rows show only addresses, match the address of `separators` from `nm`. For example, `0x00000000004000f0` is the same address as `0x4000f0`. Read the count before the percentage. The first report counts instructions in the function itself. The second includes work done by the functions it called.

With the v0.8.21 SDK and Valgrind 3.22 on x86-64 Linux, `separators` accounted for 15 instructions of its own and 95 including the call to `str.count`.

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
- A reachable call can take different paths. Test the inputs that select each one.
- Save the version you want to debug. A hover can see unsaved text.
- Match addresses to the exact executable you profiled.
- Check whether a profile includes callees before adding up counts.

## Summary

You found the call that counts the two commas, checked its argument and followed the result back to the caller. You also worked backwards from an instruction address to line 4 of `row.qq`. In [Systems idioms](systems-idioms.md) we'll read messages from a reusable buffer and test what happens when the last byte goes missing.
