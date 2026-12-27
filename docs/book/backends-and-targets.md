# Backends and targets

Suppose a worker reports that it has finished 19 out of 25 jobs. You want to display the six jobs left, both in a terminal and on a web page. How much of the program has to change?

## Start with a calculation and a test

Save Listing 3.3a as `jobs.qq`. Notice that the test supplies a different pair of numbers from the ones in `main`.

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

```sh
qq test jobs.qq
qq run jobs.qq
```

The test passes and the program prints `6`. Why bother testing a subtraction? Imagine a late update arrives after the total has changed. Now the worker says it has finished 26 out of 25 jobs.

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

On Linux, `qq build --release` defaults to `native`. On macOS the default is direct `aarch64` and the driver can switch to the C toolchain for package link inputs. Specify the target when the distinction matters.

## Cross-compile without a cross-linker

Suppose you're working on an x86-64 Linux laptop. You can build the program for an Arm server and a RISC-V board without moving the source to either machine. This is called **cross-compilation**.

```sh
qq build --release -t aarch64-linux -o jobs.arm64 jobs.qq
qq build --release -t riscv64-linux -o jobs.rv64 jobs.qq
```

Both files start with an ELF header. A loader can read the machine field to tell which instructions follow. On a Linux host with the corresponding QEMU user emulators installed, you can also try the two programs.

```sh
qq run -t aarch64-linux jobs.qq
qq run -t riscv64-linux jobs.qq
```

Each prints `6`. The `run` commands build their own temporary executables. To run the exact files you kept on an x86-64 Linux machine, use `qemu-aarch64 jobs.arm64` and `qemu-riscv64 jobs.rv64`.

How did we link two programs without installing a linker for either machine? The direct backends encode instructions themselves. For the calculation in Listing 3.3a, a backend needs an unsigned comparison, a choice of result and a subtraction. For `puts` it needs a way to write to standard output.

The backend lays out the reachable functions, the runtime routines they call and the data they refer to. It fixes up addresses and writes the executable. Neither build above invokes LLVM or a system linker.

## Look at the C output

You can see the same calculation one step before it becomes machine code by asking for C source.

```sh
qq build --release -t c11 -o jobs.c jobs.qq
```

Open `jobs.c` and look for a function that takes two `uint32_t` arguments and returns a `uint32_t`. The names have changed, but you can still recognise the comparison, the return of zero and the subtraction. This is a handy place to look if you want to see what the [C backend](../../selfhost/src/cgen.qq) handed to the C compiler.

With `-t native`, the [driver](../../selfhost/src/c_link.qq) takes the next step for you. It asks Clang to compile and link the generated C. This route also lets a package include C sources and link against installed libraries.

## Give WebAssembly a host

A Wasm instruction can subtract two integers. It can't print to your terminal on its own. The host supplies that operation.

```sh
qq run -t wasm32 jobs.qq
qq build --release -t wasm32-wasi -o jobs.wasm jobs.qq
wasmtime jobs.wasm
```

The first command uses a Node.js runner. The last command uses Wasmtime. Both print `6`. The WASI module imports functions from `wasi_snapshot_preview1`. If you use a runtime operation the WASI backend doesn't support, the build fails.

Now let's call the calculation from a browser.

```sh
qq build --release -t web --export pending -o browser jobs.qq
```

Serve the directory over HTTP. If you have Python 3, you can start a local server in the same terminal.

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

The first two lines load the page's runtime and the functions that connect JavaScript to the module. The third line waits for the instance the page started. The last line calls `pending` with the numbers from our test. You get `0`, just as the test predicted.

Stop the server with Ctrl+C. Open `browser/app.abi.json` to see how the arguments cross the boundary. Here each `word` travels as a Wasm `i32` and a JavaScript `number`.

## Fit a count into a word

What if the rest of your program stores job counts in a `uint`? Let's write a small function to turn one into a `word` before we call `pending`. Save Listing 3.3c as `wide.qq` and run `qq check wide.qq`.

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

On x86-64 Linux, `wc` printed `100112 flexgrep`. We used [the same revision](https://github.com/qq-core/qq/tree/ce1136c771e338f5000e4327839405b54d107419/examples/flexgrep) for the compiler, standard library and example. That's one standalone executable in the 100–150 KB range. If your count differs, check which sources you built and whether you kept debug information.

## Know what the next run reuses

Back in the directory with `jobs.qq`, try a second check and a check with reuse disabled.

```sh
qq check jobs.qq
qq check jobs.qq
qq check --no-cache jobs.qq
```

All three checks succeed quietly. What's different about the second one? The loader still reads the files, but the checker can reuse a previous clean result. The third command asks it to do the work again.

The [check cache](../../selfhost/src/check_cache.qq) includes the compiler identity, checking options, root files, import graph and source contents in its key. Changing an imported file can turn a hit into a miss even if the file that imports it hasn't changed. For small programs, the compiler can skip caching when reading the compiler executable would cost more than checking the program.

If you're curious about timing, try `qq check --timings jobs.qq`. The [driver](../../selfhost/src/cli_check.qq) disables this reuse when you ask for a timing report. A cached native test driver can save compilation work too. The tests still run.

An editor can keep `qq serve` running between requests. It can [recheck an edit to a function body](../../selfhost/src/serve_inc.qq) while keeping information about unchanged declarations in memory. That's a different saving from reusing a result on disk.

## Rules

- Pick the processor and the operating system together for a direct executable.
- For Wasm, pick the host that will supply the imports.
- Check the range before narrowing a count to fit an interface.
- When you measure build time, say what the compiler could reuse. When you measure file size, name the program and target.

## Summary

You ran one calculation on different processors and called it from JavaScript. The test told you whether it handled a late update. Next we'll see what the compiler can check about the instructions themselves and what the program still has to check while it runs.
