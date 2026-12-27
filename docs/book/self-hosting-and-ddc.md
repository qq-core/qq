# How qq builds itself

The compiler you run is written in qq. Start with a source checkout and no `qq` executable, though, and there's a more immediate problem. What reads [main.qq](../../selfhost/src/main.qq) the first time?

## Get the first compiler running

You'll find a separate compiler in [src/](../../src/). It's written in Rust. This is Stage 0, also called the seed. Cargo builds it before the [bootstrap script](../../selfhost/bootstrap.sh) starts. By default the script looks for the seed at `target/release/qqc`.

The seed reads the qq compiler's source, [emits C11](../../src/cli/mod.rs) and runs Clang at `-O0`. There's little point spending time optimising this first executable. Stage 1 only has to run once.

```svg diagram
<svg viewBox="0 0 488 146">
  <title>The Rust seed builds Stage 1, then two direct builds give identical compiler binaries</title>
  <desc>Each arrow compiles the same qq source. Stage 1 comes through C11. Stage 1 writes Stage 2 directly. Stage 2 writes Stage 3 directly.</desc>
  <rect class="node" x="4" y="5" width="99" height="68" rx="7"/>
  <text class="label" x="53" y="32" text-anchor="middle">Stage 0</text>
  <text class="note" x="53" y="55" text-anchor="middle">Rust seed</text>
  <path class="edge" d="M 105 39 H 128 M 122 33 L 128 39 L 122 45"/>
  <rect class="node" x="131" y="5" width="99" height="68" rx="7"/>
  <text class="label" x="180" y="32" text-anchor="middle">Stage 1</text>
  <text class="note" x="180" y="55" text-anchor="middle">via C11</text>
  <path class="edge" d="M 232 39 H 255 M 249 33 L 255 39 L 249 45"/>
  <rect class="accent" x="258" y="5" width="99" height="68" rx="7"/>
  <text class="label" x="307" y="32" text-anchor="middle">Stage 2</text>
  <text class="note" x="307" y="55" text-anchor="middle">direct</text>
  <path class="edge" d="M 359 39 H 382 M 376 33 L 382 39 L 376 45"/>
  <rect class="accent" x="385" y="5" width="99" height="68" rx="7"/>
  <text class="label" x="434" y="32" text-anchor="middle">Stage 3</text>
  <text class="note" x="434" y="55" text-anchor="middle">direct</text>
  <path class="edge" d="M 307 80 V 99 H 434 V 80 M 370 99 V 110"/>
  <text class="label" x="370" y="134" text-anchor="middle">Identical bytes</text>
</svg>
```

Each arrow reads the same qq source. The compiler and the way it generates code can change.

Stage 1 can emit machine code itself. On x86-64 Linux it writes the Stage 2 compiler as an ELF executable. That step needs no LLVM, C compiler or external linker. Stage 2 reads the same source with the same target and flags to produce Stage 3.

If the two files match byte for byte, recompiling the compiler has reached a **fixed point**. That's what `S2 == S3` means here. There's no reason to expect Stage 1 to match. Clang chose its instructions.

## Compare two ways of building the compiler

A compiler that consistently generates the wrong code can still reproduce itself. Diverse Double-Compiling (DDC) adds a second route to the compiler binary you want to check. In qq we can compare what the same source produces when compiled through Clang and when compiled directly.

Follow the second route in [bootstrap.sh](../../selfhost/bootstrap.sh). As well as writing Stage 3, Stage 2 builds a compiler through C11 and Clang, normally at `-O2`. The script calls this compiler `s2/qq`. Now ask it to read the same source and emit machine code directly. You have a third executable to compare with Stages 2 and 3.

The table lists the compilers that write each kind of output. The script compares SHA-256 digests within each row.

| Output | Compilers that must produce the same bytes |
| --- | --- |
| Direct executable | Stage 1, Stage 2 and `s2/qq` |
| Generated C11 | Stage 2, Stage 3 and `s2/qq` |
| WebAssembly | Stage 3 and `s2/qq` |

Read the first row from left to right. Stage 1 writes Stage 2. Stage 2 writes Stage 3. The compiler built by Clang writes the third copy. All three copies have to match.

If the C11 outputs differ, you can compare the generated source before involving a C compiler. For WebAssembly, the script also asks Node.js or Wasmtime to validate the module. Matching bytes alone wouldn't tell you whether a Wasm engine could read it.

Building `s3/qq` through Clang is optional. With `BOOTSTRAP_DOUBLE_CLANG=1`, `s2/qq` also builds `s3/qq` through Clang. The script then compares those two executables as well.

These checks can catch a code generation difference that changes how the next compiler runs. The builds still share source and tools. Agreement can't prove every optimisation correct or establish the trustworthiness of the seed.

## Try a smaller comparison

You can try the comparison on a program small enough to read in one go. Save Listing 3.2a as `stamp.qq`.

```qq run
main() uses io:
 puts("same source")
```

*Listing 3.2a. Give the compiler a string you can change by one byte.*

On Linux, build twice with different output filenames.

```sh
qq build --release -t x86_64-linux --verify-output -o first stamp.qq
qq build --release -t x86_64-linux --verify-output -o second stamp.qq
cmp first second
```

`cmp` prints nothing and exits with status zero if the bytes match. Change the first letter of `same` to an uppercase `S` and rerun just the second build. Now `cmp` should report the first differing byte. You've checked that the comparison can fail.

That first experiment used one compiler twice. If you've installed both compilers from a local bootstrap on x86-64 Linux, you can change the compiler instead. Put the original `stamp.qq` in the checkout root and run these commands there.

```sh
bin/qq build --release -t x86_64-linux --verify-output -o first stamp.qq
bin/qq-x64 build --release -t x86_64-linux --verify-output -o second stamp.qq
cmp first second
```

The first compiler came through Clang. The second came from the direct build. You're comparing the programs they produced. The [reproducibility tests](../../bench/repro_check.py) go further by varying the build directory, dates and other inputs that shouldn't find their way into the output.

## Rules

- For a fixed point, keep the compiler source, standard library, target and build flags the same.
- Compare like outputs. Two different compilers can produce identical executables.
- A matching pair tells you about the inputs you tried. A failing pair gives you a difference to investigate.

## Summary

You can now read the bootstrap log and tell which program wrote each file. Next we'll look at what changes when you keep the compiler and the source fixed but ask for a different target.
