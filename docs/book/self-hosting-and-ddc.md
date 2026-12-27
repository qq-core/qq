# How qq builds itself

The compiler you run is written in qq. It can even compile its own source. We call this **self-hosting**.

Now imagine you've just checked out the source and don't have a `qq` executable yet. What reads [main.qq](../../selfhost/src/main.qq) the first time? And once you have a working compiler, how can you tell whether rebuilding it would change anything?

## Get the first compiler running

You'll find a separate compiler in [src/](../../src/). It's written in Rust. This is Stage 0, also called the seed. Cargo builds it before the [bootstrap script](../../selfhost/bootstrap.sh) starts. By default the script looks for the seed at `target/release/qqc`.

The seed reads the qq compiler's source, [emits C11](../../src/cli/mod.rs) and runs Clang at `-O0`. The result is Stage 1. It's the first compiler in the picture whose source is written in qq.

## Compile the same source again

Read each arrow as an instruction to the compiler on its left. Compile the source of the qq compiler and save the result on the right.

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

Notice what changes at the second arrow. Stage 1 can emit machine code itself. On x86-64 Linux it writes the Stage 2 compiler as an ELF executable. That step needs no LLVM, C compiler or external linker. Stage 2 reads the same source with the same target and flags to produce Stage 3.

Which two files would you compare? Clang chose the instructions for Stage 1, so we have little reason to expect it to match Stage 2. But if Stage 2 and Stage 3 match byte for byte, recompiling the compiler has reached a **fixed point**. That's what `S2 == S3` means here.

## Compare two ways of building the compiler

A compiler that consistently generates the wrong code can still reproduce itself. Diverse Double-Compiling (DDC) adds a second route to the compiler binary you want to check. In qq we can compare what the same source produces when compiled through Clang and when compiled directly.

Follow the second route in [bootstrap.sh](../../selfhost/bootstrap.sh). As well as writing Stage 3, Stage 2 builds a compiler through C11 and Clang, normally at `-O2`. The script calls this compiler `s2/qq`. Now ask it to read the same source and emit machine code directly. You have a third executable to compare with Stages 2 and 3.

The table lists the compilers that write each kind of output. The script compares SHA-256 digests within each row.

| Output | Compilers that must produce the same bytes |
| --- | --- |
| Direct executable | Stage 1, Stage 2 and `s2/qq` |
| Generated C11 | Stage 2, Stage 3 and `s2/qq` |
| WebAssembly | Stage 3 and `s2/qq` |

Let's work through the first row.

1. Stage 1 writes Stage 2. Keep that executable for comparison.
2. Stage 2 writes Stage 3. Comparing those two executables checks the fixed point we saw above.
3. The compiler at `s2/qq` writes a third copy. Now we can check whether building the compiler through Clang changed the machine code it generates.

If the C11 row differs, the compilers already disagree about the source to give Clang. The script prints the hashes and removes the temporary files when it exits.

For WebAssembly, the script also asks Node.js or Wasmtime to validate the module. Matching bytes alone wouldn't tell you whether a Wasm engine could read it.

Building `s3/qq` through Clang is optional. With `BOOTSTRAP_DOUBLE_CLANG=1`, `s2/qq` also builds `s3/qq` through Clang. The script then compares those two executables as well.

These checks can catch a code generation difference that changes how the next compiler runs. The builds still share source and tools. Agreement can't prove every optimisation correct or establish the trustworthiness of the seed.

## Try a smaller comparison

You can try a byte comparison without rebuilding the compiler. Save Listing 3.2a as `stamp.qq`.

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

`cmp` prints nothing and exits with status zero if the bytes match. Let's make sure we can tell when they differ.

1. Change the first letter of `same` to an uppercase `S` in `stamp.qq`. Leave `first` alone.
2. Repeat only the command that builds `second`. Run `cmp first second` again. This time it reports the first differing byte.
3. Put the lowercase `s` back. Rebuild `second` and compare the files again. The two files agree.

## Check that both builds succeeded

There's a surprising way to get a match. Leave both executables in place and remove `uses io` from `stamp.qq`.

```qq expect-error: E105
main():
 puts("same source")
```

*Listing 3.2b. Ask for output without declaring the I/O effect.*

Repeat the command that builds `second`. This time the compiler stops.

```text
stamp.qq:1:1: error[E105]: function 'main' performs undeclared effect(s): io
stamp.qq:2:2: note: calling builtin 'puts' requires io
fix (line 1, byte 6): insert ` uses io`
```

The first line points to the declaration. The next line shows why the declaration needs `io`. The call to `puts` writes to standard output.

Try `cmp first second` once more. The files still match! The failed build left the previous `second` in place. We've just compared two old files and learnt nothing about our edit.

Let's follow the compiler's suggestion.

```qq run
main() uses io:
 puts("same source")
```

*Listing 3.2c. Declare the effect required by `puts`.*

Rebuild `second`. Now you have a successful build to compare. When you write a script to do this for you, have it stop if either build fails.

## Change the compiler

So far we've used one compiler twice. If you've installed both compilers from a local bootstrap on x86-64 Linux, you can change one more thing. Put the repaired `stamp.qq` in the checkout root and run these commands there.

```sh
bin/qq build --release -t x86_64-linux --verify-output -o first stamp.qq &&
bin/qq-x64 build --release -t x86_64-linux --verify-output -o second stamp.qq &&
cmp first second
```

The shell runs the command after each `&&` only if the previous command succeeded. That way we know both files are fresh when `cmp` runs.

The first compiler came through Clang. The second came from the direct build. You're comparing the programs they produced. The [reproducibility tests](../../bench/repro_check.py) go further by varying the build directory, dates and other inputs that shouldn't find their way into the output.

## Rules

- Check that both builds succeeded before comparing their output.
- For a fixed point, keep the compiler source, standard library, target and build flags the same.
- Compare like outputs. Two different compilers can produce identical executables.
- A matching pair tells you about the inputs you tried. A failing pair gives you a difference to investigate.

## Summary

You can now tell which program wrote each file in the bootstrap and why a match is useful only after both builds succeed. Next we'll keep the compiler and the source fixed and ask for a different target.
