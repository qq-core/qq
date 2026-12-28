# Backends and targets

Suppose a worker reports that it has finished 19 out of 25 jobs. You want to display the six jobs left, both in a terminal and on a web page. How much of the program has to change?

## Start with a calculation and a test

Save Listing 3.3a as `jobs.qq` in an empty directory. Before you run it, work out what `pending` should return for each of the two calls. Why do you think the test uses different numbers from `main`?

```qq test
pending(total,done word) word:
 if done>=total: return 0
 total-done

main() uses io alloc:
 puts(f"{pending(25,19)}")

test "late updates":
 assert(pending(25,26)==0)
```

*Listing 3.3a. Count unfinished jobs even when an update arrives late.*

Run the test first, then the program. On Linux these two commands use Clang by default.

```sh
qq test jobs.qq
qq run jobs.qq
```

The test passes and the program prints `6`. Now imagine the total changes while an update is on its way. The worker says it has finished 26 out of 25 jobs. Let's see what the test catches.

1. Save a copy of `jobs.qq` as `late.qq`. In the copy, remove the line that starts with `if done>=total`.
2. Run `qq run late.qq`. You still get `6`. Both versions subtract 19 from 25.
3. Run `qq test late.qq`. This time the assertion fails. Look for these lines in the test report.

```text
  FAIL  late.qq :: "late updates"
1 tests, 0 passed, 1 failed
```

A `word` is an unsigned 32-bit integer. Subtracting 26 from 25 wraps to 4,294,967,295. In `jobs.qq`, the early return gives us zero before we get to the subtraction. Run `qq test jobs.qq` again to check the fix. We'll use this version for every target.

## Choose where the program will run

A **target** tells the compiler what kind of output you need. A **backend** is the part of the compiler that produces it. For instance, the same x86-64 processor can run Linux or Windows. The two systems use different executable formats and calling conventions.

Here are the targets we'll use and a few others you might recognise. Run `qq help build` for the full list on your compiler.

| Target after `-t` | What you get |
| --- | --- |
| `x86_64-linux`, `aarch64-linux`, `riscv64-linux` | A Linux ELF executable for the named processor |
| `aarch64` | A Mach-O executable for Apple silicon |
| `x86_64-windows` | A Windows PE32+ executable |
| `wasm32` | A WebAssembly module for a host that supplies qq's imports |
| `web` | A browser bundle with a Wasm module and JavaScript |
| `wasm32-wasi` | A Wasm command for a WASI Preview 1 host |
| `c11` | C source |
| `native` | A host executable built from C with Clang |

Notice the difference between `aarch64` and `aarch64-linux`. They use the same instruction set, but the Linux loader expects an ELF file. An Arm server running Linux needs the second target.

On Linux, `qq build --release` defaults to `native`. On macOS the default is direct `aarch64`. The driver can switch to the C toolchain when a package needs to compile C sources. You can follow the examples below with the v0.8.21 SDK or a compiler built from source.

## Cross-compile without a cross-linker

Suppose you're working on an x86-64 Linux laptop. You can build the program for an Arm server and a RISC-V board without moving the source to either machine. This is called **cross-compilation**.

```sh
qq build --release -t aarch64-linux --verify-output -o jobs.arm64 jobs.qq
qq build --release -t riscv64-linux --verify-output -o jobs.rv64 jobs.qq
```

Both builds finish quietly. With `--verify-output`, qq checks the machine code before writing each executable. You can inspect the files without running either one. If you have GNU Binutils, try this.

```sh
readelf -h jobs.arm64
readelf -h jobs.rv64
```

Look for `Machine` in each ELF header. The first says `AArch64` and the second says `RISC-V`. That's how the loader can tell which instructions to expect.

On x86-64 Linux you can use QEMU to emulate both processors. If you have `qemu-aarch64` and `qemu-riscv64` on your path, try these commands.

```sh
qq run -t aarch64-linux jobs.qq
qq run -t riscv64-linux jobs.qq
```

Each prints `6`. The `run` commands build their own temporary executables. To run the exact files you kept, use `qemu-aarch64 jobs.arm64` and `qemu-riscv64 jobs.rv64`.

How did we link two programs without installing a linker for either machine? The direct backends encode instructions themselves. For the calculation in Listing 3.3a, a backend needs an unsigned comparison, a choice of result and a subtraction. For `puts` it needs a way to write to standard output.

The backend lays out the reachable functions, the runtime routines they call and the data they refer to. It fixes up addresses and writes the executable. These direct builds need neither LLVM nor a system linker.

## Check the code and test the result

If the machine code passes verification, do we still need our test? On x86-64 Linux, try both versions of the program. Keep the guard out of `late.qq` for this experiment.

```sh
qq test -t x86_64-linux --verify-output jobs.qq
qq test -t x86_64-linux --verify-output late.qq
```

The compiler builds a little program called a *test driver* to call your test. Both drivers pass verification. Only the first test passes. In `late.qq`, the driver runs the subtraction exactly as we wrote it. Look for `qq trap 0x01` on standard error. That's the code for a failed assertion.

Can we run the same test on Arm? `qq build` can verify an executable for another machine. `qq test` also has to run the driver. If you have `qemu-aarch64` on your path, try this on x86-64 Linux.

```sh
qq test -t aarch64-linux --verify-output jobs.qq
```

The test passes. Now change just `aarch64-linux` to `aarch64`. With the v0.8.21 SDK on x86-64 Linux, we saw `FAIL` again, this time without a trap code. Why? `aarch64` asks qq for a macOS executable. Linux couldn't start the driver, so the assertion never ran. Restore `aarch64-linux` and the test passes again.

For `qq test --verify-output`, use `-t` to choose a direct Linux, macOS or Windows target your machine can run. See `qq help test` for the list. Use `x86_64-windows` only on Windows. Leave off `--doc` and `--trace`. The `-t native` option uses the C toolchain, whose output qq can't verify.

## Look at the C output

You can see the same calculation one step before it becomes machine code by asking for C source.

```sh
qq build --release -t c11 -o jobs.c jobs.qq
```

Open `jobs.c` and look for a function that takes two `uint32_t` arguments and returns a `uint32_t`. In our build the [C backend](../../selfhost/src/cgen.qq) called it `qqf_0`. Follow the arguments in order. The first stands for `total` and the second for `done`. Can you find the comparison that keeps us from subtracting 26 from 25?

With `-t native`, the [driver](../../selfhost/src/c_link.qq) takes the next step for you. It asks Clang to compile and link the generated C. This route also lets a package include C sources and link against installed libraries.

## Give WebAssembly a host

A Wasm instruction can subtract two integers. It can't print to your terminal on its own. The host supplies that operation.

```sh
qq run -t wasm32 jobs.qq
qq build --release -t wasm32-wasi --verify-output -o jobs.wasm jobs.qq
wasmtime jobs.wasm
```

The first command uses a Node.js runner and prints `6`. For `wasm32-wasi`, build the file first and give it to a WASI host such as Wasmtime. It prints `6` too. This module imports functions from `wasi_snapshot_preview1`. If you use a runtime operation the WASI backend doesn't support, the build fails.

For Wasm, `--verify-output` checks the module before qq writes it. [Which checks run](verification-and-runtime.md#read-the-receipt) depends on which edition you're using. The host still validates the module when it loads it.

Now let's call the calculation from a browser.

```sh
qq build --release -t web --export pending --verify-output -o browser jobs.qq
```

Look inside `browser`. The file qq checked is `app.wasm`. The bundle also contains the JavaScript that loads it. Let's try them together. If you have Python 3, start a local HTTP server from the directory containing `jobs.qq`.

```sh
python3 -m http.server 8000 --bind localhost --directory browser
```

Open `http://localhost:8000/`. You'll see `6` in the browser console. The [JavaScript runtime](../../selfhost/src/wasm_web.qq) loads `app.wasm`, supplies the imports and runs `main`.

`--export pending` also makes the function available to JavaScript. Try this in the console on that page.

```js
const { ready } = await import("./qq_web.js")
const { bindExports } = await import("./app.mjs")
const jobs = bindExports((await ready).instance)
jobs.pending(25, 26)
```

*Listing 3.3b. Call the same function on the instance the page already started.*

The first two lines load the page's runtime and the functions that connect JavaScript to the module. The third line waits for the instance the page started. The last line calls `pending` with the numbers from our test. You get `0`, just as the test predicted. Now try `jobs.pending(25, 19)` in the same console. There's our `6` again.

Why use `bindExports`? Let's try the largest `word`, `0xffff_ffff`. That's 4,294,967,295, the result of our subtraction in `late.qq`. This time it's the right answer if all those jobs are still waiting.

1. In the same console, enter `const raw = (await ready).instance.exports` to get the Wasm exports directly.
2. Try `raw.pending(0xffff_ffff, 0)`. You get `-1`. How can we have a negative number of jobs left?
3. Try `jobs.pending(0xffff_ffff, 0)`. Now you get `4294967295`.

Both times, Wasm returns an `i32` with all 32 bits set. JavaScript reads a raw `i32` result as a signed integer, so you see `-1`. Open `browser/app.abi.json` and look for `result`. See the `u32`? That's qq's unsigned `word`. The [binding qq generates](../../selfhost/src/wasm_bind.qq) in `app.mjs` uses that type to give you the full count as a JavaScript `number`.

Now add one job. Try `jobs.pending(0x1_0000_0000, 0)`. The binding checks the arguments and throws `RangeError: integer out of range` before `pending` runs. Change the total back to `0xffff_ffff` and the call succeeds again. Stop the server with Ctrl+C.

## Fit a count into a word

What if that extra job comes from another qq function? Suppose it returns the total as a `uint`. Let's try to convert the count to a `word` before we call `pending`. Save Listing 3.3c as `wide.qq` and run `qq check wide.qq`.

```qq expect-error: E116
job_count(total uint) word: total

test "small count":
 assert(job_count(25)==25)
```

*Listing 3.3c. Return a 64-bit count where a 32-bit count is required.*

```text
wide.qq:1:29: error[E116]: type mismatch: expected 'word', got 'uint' (check 'total <= 4294967295' before 'total as word')
```

But 25 fits! Why does the compiler reject the program? Look at the function signature again. We've promised to return a `word` for **every** `uint` a caller might pass. A `uint` has 64 bits, so we can't keep that promise for all of them.

Let's return an optional instead. Replace the contents of `wide.qq` with Listing 3.3d.

```qq test
job_count(total uint) ?word:
 if total>0xffff_ffff: return none
 total as word

test "job counts":
 assert(job_count(25)==25)
 assert(job_count(0xffff_ffff)==0xffff_ffff)
 assert(job_count(0x1_0000_0000)==none)
```

*Listing 3.3d. Test a small count and both sides of the limit.*

Run `qq test wide.qq`. The first two counts fit, including `0xffff_ffff`, the largest `word`. The last count is just one larger. The function returns `none` before the conversion can discard the high bit.

## Account for the bytes

The size of the program depends on what you pull in. For example, [flexgrep](../../examples/flexgrep/main.qq) walks directories, matches patterns and prints results. From the repository root, try this on Linux.

```sh
qq build --release -t x86_64-linux -o flexgrep examples/flexgrep/main.qq
wc -c flexgrep
```

On x86-64 Linux, `wc` printed `100072 flexgrep`. We used [the same revision](https://github.com/qq-core/qq/tree/960694cbc79b58e93d2a0a7a5c1af8512313bcbb/examples/flexgrep) for the compiler, standard library and example. That's about 100 KB for this standalone executable. If your count differs, check the target, the versions of all three inputs and whether you kept debug information.

## Know what the next run reuses

Back in the directory with `jobs.qq`, try a second check and a check with reuse disabled.

```sh
qq check jobs.qq
qq check jobs.qq
qq check --no-cache jobs.qq
```

All three checks succeed quietly. The output alone can't tell you whether the second check reused anything. The loader still reads the files. If the checker finds a matching clean result, it can stop there. The third command asks it to do the work again.

The [check cache](../../selfhost/src/check_cache.qq) includes the compiler identity, checking options, root files, import graph and source contents in its key. Changing an imported file can turn a hit into a miss even if the file that imports it hasn't changed. For small programs, the compiler can skip caching when reading the compiler executable would cost more than checking the program.

What if you change just the body of `pending`? The old result no longer applies. If the declarations still match, the checker can sometimes [restore checked modules](../../selfhost/src/mod_cache_check.qq) and recheck the edit. A long-running `qq serve` process can [keep those declarations in memory](../../selfhost/src/serve_inc.qq) between requests.

Try `qq check --timings jobs.qq`. The [driver](../../selfhost/src/cli_check.qq) turns off reuse of clean checks when you ask for timings.

### Did the test run again?

If you see `PASS` twice, how do you know the test ran twice? On Linux with `strace` installed, let's watch the second run.

```sh
qq test -t native jobs.qq
strace -f -e execve \
  -o jobs.trace \
  qq test -t native jobs.qq
```

Open `jobs.trace`. Each `execve` line shows an attempt to start a program. The `-f` option follows child processes too. Near the end, look for a filename starting with `qq_tst_`. That's our test driver. The `= 0` at the end of the line tells you it started successfully.

Now look above that line for Clang and the linker (`ld` on our machine). On the v0.8.21 SDK and the checkout we used for `flexgrep`, qq can reuse the whole driver. If you don't see either tool, add `--no-cache` just after `test` in the second command and try again. Both should appear.

If your checkout includes [the change to native test linking](https://github.com/qq-core/qq/commit/c1fd4141c8eb6f80620c6c273a3e9224e79171dc), qq links the driver on every run. Why link again if `jobs.qq` hasn't changed? Your system libraries may have changed. The [C backend](../../selfhost/src/c_link.qq) can still reuse object files for bundled C sources.

## Rules

- Pick the processor and the operating system together for a direct executable.
- Verify the emitted code and test the answers your callers expect.
- For Wasm, pick the host that will supply the imports.
- Check the range before narrowing a count to fit an interface.
- When you measure build time, say what the compiler could reuse. When you measure file size, name the program and target.

## Summary

You ran the same `pending` function on different processors and called it from JavaScript. You also saw why we still need a test. Even the version with the wrong answer passed output verification. Next we'll [look inside the verifier](verification-and-runtime.md#verify-a-build) and see which checks the program still makes as it runs.
