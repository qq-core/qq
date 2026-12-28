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

Replace `typo.qq` with Listing 3.5c. Now `qq check typo.qq` succeeds and `qq run typo.qq` prints `2`.

## Which test ran?

What happens when a row has no commas? Let's put the answer in the documentation for `separators`. Save Listing 3.5d as `main.qq` alongside `row.qq`. Can you spot both tests?

```qq test
import std/str

/// Count the commas in one row.
///
/// ~~~qq test
/// import main
/// test "no commas":
///  n=main.separators("abc")
///  assert(n==0)
/// ~~~
separators(row str) uint:
 str.count(row,",")

test "empty middle field":
 assert(separators("a,,c")==2)
```

*Listing 3.5d. Two tests for `separators`, one in a documentation comment.*

Run `qq doc --no-deps main.qq`. Look for the example between the two lines of tildes. Notice how qq has removed the `///` from each line. Now run these commands and compare the test names.

```sh
qq test main.qq
qq test --doc main.qq
```

Both commands report one passing test. The first runs `empty middle field`. The second runs `no commas`.

Why write `main.separators` when `separators` is right below the comment? With `--doc`, qq [loads the example separately](../../selfhost/src/load_test_source.qq) and runs it with the interpreter. The prefix `main.` tells qq to look in `main.qq`. Here the call gives qq enough information to find the module even if you leave out `import main`.

1. Change `n==0` to `n==1` on line 9. Try `qq check main.qq` and `qq test main.qq`. Both succeed. Now run `qq test --doc main.qq`. It reports `assert failed at main.qq:9`. There are no commas in `"abc"`.
2. Leave the mistake in place and change `~~~qq test` to `~~~qq` on line 5. Run `qq test --doc main.qq` again. Look at the count. The command succeeds with `0 tests, 0 passed, 0 failed`. You can still see the example in `qq doc --no-deps main.qq`. The `qq` label names the language. Adding `test` tells qq to run the example.
3. Restore `~~~qq test` and `n==0`. Run `qq test --doc main.qq` once more and check that `no commas` passes.

Let's return to `row.qq` and look inside the call to `str.count`.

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

If `qq pkg-audit --help` succeeds, you can [check a dependency's permissions](trust-and-auditing.md#check-a-dependency-before-granting-access) with `qq pkg-audit --json` in a project with a `qq.toml`. A project with no package dependencies can print `[]` and still reach the trusted code in `str.count`.

### Which functions did the test enter?

The safety report showed us where a call could go. A *coverage report* tells us which parts of our program ran during a test.

Look for `--coverage` in `qq help test`. On the v0.8.21 SDK and the checkout above, `qq test --coverage row.qq` stops with `qq test: unknown flag --coverage`. If your copy lacks the flag, skip to [Hover before you save](#hover-before-you-save). We'll [watch the eight-byte read](#watch-the-eight-byte-read) in the debugger.

[A later checkout](https://github.com/qq-core/qq/tree/a2b8dacdd9bb86c3a7d443310e167e06d4dc9c32) supports coverage and profiling. It still prints `qq 0.8.21`. We'll use this checkout for the coverage and allocation examples. If you have `--coverage` and Clang, try these commands with Listing 3.5a.

```sh
qq test --coverage -t native \
  row.qq
qq test --coverage -t native \
  --json row.qq
```

The test passes. Why does the report say `Coverage: 1/2 measured sites (50%)`?

With `-t native`, qq builds the test driver through C11. The compiler picks [function entries and tagged error sites](../../selfhost/src/cli_cov.qq) to measure. For each site, [the generated C](../../selfhost/src/cov_emit.qq) reserves one byte, initially zero. Each visit sets that byte to one. Calling the same function twice still marks just one entry.

In `row.qq` we have two functions. Our test calls `separators` directly. Which function did we miss? Look under `uncovered` in the JSON report. You'll find `main` on line 6.

1. Change the row in the test on line 11 to `"abcd,,fg"`. Will the eight-byte read change the percentage? Run the first command again. You still get 50%. We entered the same function in `row.qq`. The report leaves out the standard library, including `str.count`.
2. Add `--min-coverage 51` before `row.qq`. The test still passes, but the command exits with status 1 and reports `Coverage is below 51%`. Try a minimum of 50. Now both the test and the coverage check pass.
3. Restore Listing 3.5a so our inputs and line numbers agree.

Now try `qq test --coverage -t native main.qq`. You get `Coverage: 1/1 measured sites (100%)`. Did both tests run? Read the name again. Only `empty middle field` ran. It called `separators`, the only function to measure in that file.

Let's see if we can get 100% coverage with a failing test. Change `n==0` to `n==1` on line 9 of `main.qq`. Repeat the coverage command. You still get 100%. Now run `qq test --doc main.qq`. The assertion in `no commas` fails. The coverage report only tells us about the tests we ran. Restore `n==0` and check that `no commas` passes again.

Can we collect coverage while [verifying the test driver](backends-and-targets.md#check-the-code-and-test-the-result)? On x86-64 Linux, try `qq test --coverage -t x86_64-linux --verify-output row.qq`. On this checkout, qq reports `qq test: --coverage requires the hosted C11 test target (-t native)`. Remove `--coverage` and the test passes. We need two runs because qq verifies the machine code it emits directly and collects coverage through C11.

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

The direct backend [reserves a place on the stack](../../selfhost/src/dap_slots.qq) for `n`. The [DWARF debug information](../../selfhost/src/dap_dwarf.qq) tells GDB where to find it once the assignment has stored the value. That's why we set the breakpoint after line 7.

### Where did the argument go?

Can we inspect `row` in the direct build too? Run `qq help dap`. If you don't see `Set direct to true`, [skip to the next section](#find-a-source-line-from-an-address). You can still use the Clang build to inspect strings and collections.

Start GDB with the [value printer](#with-gdb), replacing `./app` with `./row.direct`. Repeat the `directory` command you used to [find the standard library](#watch-the-eight-byte-read).

1. Type `break row.qq:4`, then `run` and `info args`. You may see `row = <optimized out>`. Didn't we build with `-O0`?
2. Type `step` to enter `str.count`, then `up` to select its caller, `separators`. Notice we're looking at line 4 again.
3. Type `print /r row`. The `/r` asks GDB to show the [fields of the string](../../selfhost/src/dap_types.qq) without using the printer. Look for `ptr` and `len = 4`.
4. Type `print row`. The printer reads four bytes starting at `ptr` and shows you `"a,,c"`. Type `continue`, then `quit`.

Line 4 covers several instructions. Here, `<optimized out>` means GDB has no location for `row` at the first stop. `step` runs past the instructions that save `row` on the stack. `up` changes the frame you're looking at without running another instruction.

## Find a source line from an address

A profiler often starts at the other end, with an instruction address. On x86-64 Linux, try a direct build and inspect it with GNU Binutils.

```sh
qq build --profile -t x86_64-linux -o row.prof row.qq
nm row.prof
readelf --debug-dump=decodedline row.prof
```

`qq build --profile` enables release mode and keeps symbols and frame pointers on this target. It prepares the executable for a profiler. We haven't run `row.prof` yet, so we haven't measured anything.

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

In our example, 95 minus 15 leaves 80 instructions in `str.count`. Adding 80 to 95 would count the same work twice.

Your compiler may give you different counts. Subtract the first count for `separators` from the second. Find the address of `str.count` in the output of `nm` and look it up in the second report. Does its count match your result?

Instruction counts don't tell you how long each instruction took. For a speed comparison, run the program outside the profiler on representative input and check that the output still agrees.

## Count the bytes in a copy

We used `qq build --profile` to prepare an executable for Callgrind. Can qq collect measurements itself? Try `qq help profile`. On the v0.8.21 SDK and [the earlier checkout](#check-which-tools-you-have), you'll see `qq help: unknown command 'profile'`. If so, skip to the [rules](#rules).

If you have `qq profile` on x86-64 or Arm64 Linux, try `qq profile row.qq`. This command builds and runs the program. Our program can finish before the first sample. If it does, you may see this message.

> qq profile: no CPU samples. Use a longer CPU workload

We can still count allocation requests. What happens if we copy the row into a buffer before we count the commas? Save Listing 3.5e as `copy.qq`.

```qq run
import std/str

separators(row str) uint:
 str.count(row,",")

main() uses io alloc:
 use text=str.buf_from("a,,c")
 n=separators(text.as_str())
 puts(f"{n}")
```

*Listing 3.5e. Count the commas in a copy of the row.*

Run `qq run row.qq` and `qq run copy.qq`. Both print `2`. With `--allocations`, qq counts calls and requested bytes as the program runs. Choose new filenames for the recordings. The `--save` option won't overwrite a file.

```sh
qq profile --allocations \
  --save row.json row.qq
qq profile --allocations \
  --save copy.json copy.qq
qq profile --compare \
  row.json copy.json
```

Find `requested_bytes` in the comparison. On x86-64 Linux we saw it go from 0 to 4. Each character in `"a,,c"` takes one byte. The buffer holds a copy of all four. The call to `text.as_str()` lets `separators` read those bytes without making another copy. The count leaves out the allocator's own bookkeeping.

Try changing `"a,,c"` to `"a,c"` in `copy.qq`. Repeat the second command with `one.json` as the filename. Compare the two recordings again.

```sh
qq profile --compare \
  row.json one.json
```

This time you get a message in place of a table.

> qq profile: program output differs. Compare runs with identical stdout

We saved a byte, but we lost a comma. Run `qq run copy.qq` to see the new answer, `1`. The [comparison](../../selfhost/src/prof_compare.qq) checks that the settings match and the two runs wrote the same bytes to standard output. Put the comma back in `copy.qq` and check that it prints `2` again.

## Rules

- Use `qq view` to read unfamiliar syntax and `qq check` to check the calls.
- Read the test names and totals. `qq test --doc` can succeed without running a test.
- A function can take different paths. Test the inputs that select each one, even if coverage already counts the function.
- Save the version you want to debug. A hover can see unsaved text.
- Match addresses to the exact executable you profiled. Compare runs with the same settings and output.
- Check whether a profile includes callees before adding up counts.

## Summary

You found the call that counts the two commas, checked its argument and followed the result back to the caller. You also worked backwards from an instruction address to line 4 of `row.qq`. In [Systems idioms](systems-idioms.md) we'll read messages from a reusable buffer and test what happens when the last byte goes missing.
