# How qq builds itself

In [From source to executable](compiler-pipeline.md), you gave the compiler a small program called `route.qq`. What if you gave it the source of the compiler instead? The compiler you run is written in qq, so it can compile itself. We call this **self-hosting**.

Now imagine you've just checked out the source and don't have a `qq` executable yet. What reads [main.qq](../../selfhost/src/main.qq) the first time? And once you have a working compiler, how can you tell whether rebuilding it would change anything?

## Get the first compiler running

You'll find a separate compiler in [src/](../../src/). It's written in Rust. This is Stage 0, also called the seed. You build it with Cargo before running the [bootstrap script](../../selfhost/bootstrap.sh). By default the script looks for the seed at `target/release/qqc`. You can follow along here with an installed copy of qq. We'll try the comparison on a two-line program.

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

Which two files would you compare? Clang chose the instructions for Stage 1, so we have little reason to expect it to match Stage 2. Now look at the two direct builds. If Stage 2 and Stage 3 match byte for byte, recompiling the compiler has reached a **fixed point**. That's what `S2 == S3` means here.

## Compare two ways of building the compiler

A compiler that consistently generates the wrong code can still reproduce itself. Diverse Double-Compiling (DDC) asks whether you can reproduce a compiler binary starting with a different compiler. Let's see where qq's bootstrap introduces that difference and what the two routes share.

Start at Stage 2 in the diagram. The script calls this compiler `stage2_direct`. As well as writing Stage 3, it builds a compiler through C11 and Clang, normally at `-O2`. That gives you `s2/qq`. Now ask `s2/qq` to read the same source and emit machine code directly. You get a third direct build, `stage4_direct`.

## Read the comparisons

On x86-64 Linux with the default optimisation level, look for this line in the bootstrap output.

```text
[6/8] Verifying direct x86_64 ELF64 SHA-256 fixed point (Stage 1 == Stage 2_direct == Stage 2 -O2)
```

Did you expect to see Stage 1 here? The heading names the **compilers**. The three lines below it give SHA-256 digests of the **files they wrote**.

| Digest | Compiler in the heading | What it wrote |
| --- | --- | --- |
| First | `Stage 1` | Stage 2 in the diagram |
| Second | `Stage 2_direct` | Stage 3 in the diagram |
| Third | `Stage 2 -O2` (`s2/qq`) | A third direct build, `stage4_direct` |

Compare the first two digests to check the fixed point. Compare the first and third to see whether rebuilding through Clang changed the machine code the compiler emits. Both routes through the last two rows start at `stage2_direct`. Agreement here can't tell us whether the original seed was built from the source we read.

The steps on either side compare two other kinds of output.

- In step 5, the two direct compilers in the diagram and `s2/qq` each emit C11. If the digests differ, the compilers already disagree about the source to give Clang.
- In step 7, `s2/qq` and Stage 3 each emit WebAssembly. The script also asks Node.js or Wasmtime to validate the module. Matching bytes alone wouldn't tell you whether a Wasm engine could read it.

With `BOOTSTRAP_DOUBLE_CLANG=1`, `s2/qq` also builds `s3/qq` through Clang. Step 5 then compares those two executables as well. The script removes its temporary files when it exits, so keep the log if you want to compare the digests later.

## Try a smaller comparison

You can try a byte comparison without rebuilding the compiler. Save Listing 3.2a as `stamp.qq`.

```qq run
main() uses io:
 puts("same source")
```

*Listing 3.2a. Give the compiler a string you can change by one byte.*

On x86-64 Linux, build twice with different output filenames. Each build uses [`--verify-output`](verification-and-runtime.md#verify-a-build) to check its own machine code. We'll use `cmp` to compare the two files.

```sh
qq build --release -t x86_64-linux --verify-output -o first stamp.qq
qq build --release -t x86_64-linux --verify-output -o second stamp.qq
cmp first second
```

`cmp` prints nothing and exits with status zero if the bytes match. Let's make sure we can tell when they differ.

1. Change the first letter of `same` to an uppercase `S` in `stamp.qq`. Leave `first` alone.
2. Repeat only the command that builds `second`. Run `cmp first second` again. This time it exits with status 1.

Here's what GNU `cmp` printed with the v0.8.21 release on x86-64 Linux.

```text
first second differ: byte 450, line 1
```

That's a position in the executable. Your compiler might put the string at a different offset. Run `./second` and you'll see `Same source`. Now put the lowercase `s` back. Rebuild `second` and compare the files again. The two files agree.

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

So far we've used one compiler twice. If you're using the v0.8.21 Linux SDK, you can stop here. It ships `bin/qq`. A local bootstrap with `--install` on x86-64 Linux gives you a second compiler too.

- `bin/qq` comes from `s2/qq`, the compiler built through Clang.
- `bin/qq-x64` is Stage 3 in the diagram, the compiler built directly.

If you have both, put the repaired `stamp.qq` in the checkout root and run these commands there.

```sh
bin/qq build --release -t x86_64-linux --verify-output -o first stamp.qq &&
bin/qq-x64 build --release -t x86_64-linux --verify-output -o second stamp.qq &&
cmp first second
```

The shell runs the command after each `&&` only if the previous command succeeded. That way we know both files are fresh when `cmp` runs.

Once again, `cmp` is quiet. The two compilers can have different bytes and still produce identical executables from `stamp.qq`. The [reproducibility tests](../../bench/repro_check.py) go further by varying the build directory, dates and other inputs that shouldn't find their way into the output.

## Rules

- Check that both builds succeeded before comparing their output.
- For a fixed point, keep the compiler source, standard library, target and build flags the same.
- Compare like outputs. Two different compilers can produce identical executables.
- A matching pair tells you about the inputs you tried. A failing pair gives you a difference to investigate.

## Summary

You can now tell which program wrote each file in the bootstrap and why a match is useful only after both builds succeed. In [Backends and targets](backends-and-targets.md), we'll keep the compiler and the source fixed and ask for a different target.
