# Backends and targets

Suppose a worker reports that it has finished 19 out of 25 jobs. You want to display the six jobs left, both in a terminal and on a web page. How much of the program has to change?

Let's start with the calculation. Save Listing 3.3a as `jobs.qq`.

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

The test passes and the program prints `6`. Try removing the guard in `pending`. The program still prints `6`, but the test fails. A `word` is an unsigned 32-bit integer. Subtracting 26 from 25 wraps to 4,294,967,295. Put the guard back before we change targets.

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

From one machine you can write executables for two others.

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

The direct backends encode instructions themselves. For the calculation in Listing 3.3a, a backend needs an unsigned comparison, a choice of result and a subtraction. For `puts` it needs a way to write to standard output. It lays out the reachable functions, the runtime routines they call and the data they refer to. It fixes up addresses and writes the executable. Neither build above invokes LLVM or a system linker.

## Look at the C output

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

You get `0`, just as the test predicted. You can stop the server with Ctrl+C. Open `app.abi.json` to see how the arguments cross the boundary. Here each `word` travels as a Wasm `i32` and a JavaScript `number`.

## Account for the bytes

The size of the program depends on what you pull in. For example, [flexgrep](../../examples/flexgrep/main.qq) walks directories, matches patterns and prints results. From the repository root, try this on Linux.

```sh
qq build --release -t x86_64-linux -o flexgrep examples/flexgrep/main.qq
wc -c flexgrep
```

With qq 0.8.21 on x86-64 Linux this produced a standalone 100,112-byte executable. That's one example in the 100–150 KB range. A program that only prints a string can be much smaller. Adding a parser or keeping debug information can make a program much larger.

## Know what the next run reuses

Back in the directory with `jobs.qq`, try a second check and a check with reuse disabled.

```sh
qq check jobs.qq
qq check jobs.qq
qq check --no-cache jobs.qq
```

The [check cache](../../selfhost/src/check_cache.qq) includes the compiler identity, checking options, root files, import graph and source contents in its key. Changing an imported file can turn a hit into a miss even if `jobs.qq` hasn't changed. The loader still reads the files. A previous clean result can save the checking work. A cached native test driver can save compilation work too. The tests still run.

An editor can keep `qq serve` running between requests. It can [recheck an edit to a function body](../../selfhost/src/serve_inc.qq) while keeping information about unchanged declarations in memory. That's a different saving from reusing a result on disk.

## Rules

- Pick the processor and the operating system together for a direct executable.
- For Wasm, pick the host that will supply the imports.
- When you measure build time, say what the compiler could reuse. When you measure file size, name the program and target.

## Summary

You ran one calculation on different processors and called it from JavaScript. Next we'll look at what the compiler can check after it has written the instructions, and what the running program still has to check for itself.
