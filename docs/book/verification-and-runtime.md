# What the compiler checks and what the runtime checks

Suppose you reserve space for 24 bytes, push one byte and try to read the second. There's room for it. Why does the program stop, even when the compiler has verified the executable?

Let's arrange to try two different reads without rebuilding the program. Save Listing 3.4a as `slots.qq`.

```qq run
import std/vec

main() uses io alloc:
 use v=vec.with_cap<byte>(24)
 v.push(7)
 i=args_len()-1
 puts(f"{v[i]}")
```

*Listing 3.4a. Read one byte from a vector.*

Follow the three numbers in `main` before you run it.

1. `with_cap<byte>(24)` reserves space for 24 elements. The vector starts out empty.
2. `push(7)` puts a single byte at index 0. The length is now 1.
3. `args_len()` counts the program name too. Subtracting one gives us index 0 when you supply no arguments and index 1 when you supply one.

## Check the index in the source

Remember how [`qq verify` checked the index in a seat code](trust-and-auditing.md#keep-the-length-with-the-bytes)? Let's ask it about `v[i]`. Run `qq verify --root-only --json slots.qq` and look in the `obligations` array.

```json
{"fn":"main","file":"slots.qq","line":7,"kind":"bounds","status":"unknown"}
```

The seat code had a length check before the read. Here the index depends on the arguments you'll pass when you run the program. The verifier can't prove the read is always in bounds. That's what `unknown` means.

Why is there only one entry when the totals at the start of the report are so much larger? `--root-only` shows you the obligations from `slots.qq`. The totals still include the imported modules.

## Verify a build

On x86-64 Linux, build the program with output verification and ask for a receipt.

```sh
qq build --release -t x86_64-linux --verify-output --receipt slots.json -o slots slots.qq
./slots
```

The build succeeds quietly. It's `./slots` that prints `7`. How could verification succeed when we just saw `unknown`? With `--verify-output`, a separate [x86-64 decoder and verifier](../../selfhost/src/verify_mc_x64.qq) reads the bytes produced by the backend. It can answer questions about the instructions themselves. When a branch jumps to an address, does an instruction actually start there?

```svg diagram
<svg viewBox="0 0 458 207">
  <title>Output verification happens after emission and before writing the executable</title>
  <desc>The backend produces an ELF image in memory. The verifier decodes it and checks control flow. A failed check stops the build. A successful check allows the driver to write the file.</desc>
  <rect class="node" x="4" y="5" width="118" height="62" rx="7"/>
  <text class="label" x="63" y="31" text-anchor="middle">Backend</text>
  <text class="note" x="63" y="53" text-anchor="middle">Emit bytes</text>
  <path class="edge" d="M 125 36 H 150 M 144 30 L 150 36 L 144 42"/>
  <rect class="node" x="154" y="5" width="139" height="62" rx="7"/>
  <text class="label" x="224" y="31" text-anchor="middle">ELF image</text>
  <text class="note" x="224" y="53" text-anchor="middle">In memory</text>
  <path class="edge" d="M 296 36 H 321 M 315 30 L 321 36 L 315 42"/>
  <rect class="accent" x="325" y="5" width="129" height="62" rx="7"/>
  <text class="label" x="390" y="31" text-anchor="middle">Verifier</text>
  <text class="note" x="390" y="53" text-anchor="middle">Decode bytes</text>
  <path class="edge" d="M 390 68 V 98 H 87 V 144 M 81 138 L 87 144 L 93 138 M 390 98 V 144 M 384 138 L 390 144 L 396 138"/>
  <text class="note" x="102" y="129">Fail</text>
  <text class="note" x="374" y="129" text-anchor="end">Pass</text>
  <rect class="node" x="4" y="148" width="166" height="54" rx="7"/>
  <text class="label" x="87" y="181" text-anchor="middle">Stop the build</text>
  <rect class="accent" x="264" y="148" width="190" height="54" rx="7"/>
  <text class="label" x="359" y="181" text-anchor="middle">Write the executable</text>
</svg>
```

On x86, instructions vary in length. A jump can land inside the code section and still be wrong. The verifier decodes instructions to find their boundaries, then checks that direct branches land on those boundaries. It also tracks the stack across branches and checks alignment at calls. A failure stops the [driver](../../selfhost/src/receipt.qq) before it writes the new executable.

## Read the receipt

Open `slots.json`. Find `"backend_verified": true`. Now look a few lines above it. With the v0.8.21 release on x86-64 Linux, we got these two lines.

```text
  "bounds_proved": 7,
  "bounds_retained": 14,
```

Where did all those checks come from? We wrote just one `v[i]`. The [bounds counts](../../selfhost/src/verify.qq) include index and slice expressions in reachable library functions too. The source analysis proved seven accesses safe and marked fourteen as needing a check. The receipt counts those places in the source. Running `./slots` a hundred times won't change either count.

Let's build the same program again. Keep `--receipt` and leave out `--verify-output`. Do you expect the executable to change?

```sh
qq build --release -t x86_64-linux --receipt plain.json -o plain slots.qq &&
cmp slots plain
```

`cmp` prints nothing and exits with status 0. Open `plain.json`. You'll find `"backend_verified": false` and `"verified_functions": 0`. Asking for a receipt alone records the build without running the output verifier. The verifier reads the bytes without changing them.

Compare two more fields in the [receipts](../../selfhost/src/receipt.qq).

- `source_sha256` covers the normalised names and contents of all the source files the compiler loaded, including imports. Changing your standard library can change this value even if `slots.qq` stays the same.
- `artifact_sha256` covers the bytes of the output file. Look for the same value in both receipts. You can also check the file's size against `artifact_bytes`.

Try adding `// Read a sample.` on a new line at the end of `slots.qq`. Repeat just the build of `plain`. The source hash changes. The comment generates no instructions, so `cmp slots plain` still finds identical bytes. Remove the comment before you continue.

Keep the compiler and standard library together when you compare results. The published v0.8.21 SDK and a later build from source can both report `"compiler": "0.8.21"` and give you different counts and hashes.

The checks depend on the format. The Linux ELF, Arm macOS, x86-64 Windows and raw 32-bit RISC-V targets have machine-code checks. You can't use `--verify-output` to check an executable linked by Clang through `-t native`.

The v0.8.21 SDK checks a Wasm module's structure, including the order and lengths of its sections. A build from the current source also [decodes the instructions](../../selfhost/src/verify_mc_wasm.qq). For example, a direct call names its destination by index. The verifier checks that the index refers to a function the module defines or imports. The Wasm engine still checks that each instruction gets the stack types it expects.

## Run the same executable with one argument

Think back to the length and index you worked out above. Which of them changes if we add an argument?

```sh
./slots extra
```

This time the program exits with status 1 and reports the line that read the vector.

```text
qq trap 0x05 (bounds) at slots.qq:7
```

The index changed to 1. The length stayed at 1. An index has to be **less than** the length, so only index 0 is valid. Try `./slots` again and you'll get `7` back. Both runs used exactly the file you verified. Checking that a branch leads to a real instruction can't tell the compiler how many arguments you'll pass tomorrow.

In a release build, bounds and integer division checks stay on. Where the compiler can prove a check will pass, it can leave out the branch. The [compact trap table](../../selfhost/src/trap_table.qq) lets checks share reporting code and keep a source location.

What does `--strip-traps` remove? Let's try the same bad index again.

```sh
qq build --release -t x86_64-linux --verify-output --strip-traps -o stripped slots.qq
./stripped extra
```

```text
qq trap 0x05
```

The program still exits with status 1. We've lost the source location and the word `bounds`. You can still use the code to find out what happened.

| Code | What happened |
| --- | --- |
| `0x01` | An assertion failed |
| `0x05` | An index or slice went out of bounds |
| `0x10` | Integer division or remainder used a zero divisor |
| `0x12` | An allocation failed or the requested size was too large |

## Follow the pointer

Here's how [Vec](../../std/vec.qq) and the direct x86-64 Linux allocator see the same storage after the push. The widths in the drawing are for the labels. The byte counts give the actual sizes.

```svg diagram
<svg viewBox="0 0 464 264">
  <title>One live byte in a vector with capacity 24</title>
  <desc>The vector has three eight-byte fields. Its pointer skips a sixteen-byte allocation header. A thirty-two-byte payload holds one live byte, twenty-three spare bytes and eight bytes of allocator padding.</desc>
  <text class="label" x="6" y="22">Vector</text>
  <rect class="accent" x="107" y="4" width="100" height="47" rx="6"/>
  <text class="label" x="157" y="33" text-anchor="middle">ptr</text>
  <rect class="node" x="211" y="4" width="110" height="47" rx="6"/>
  <text class="label" x="266" y="33" text-anchor="middle">len = 1</text>
  <rect class="node" x="325" y="4" width="134" height="47" rx="6"/>
  <text class="label" x="392" y="33" text-anchor="middle">cap = 24</text>
  <path class="edge" d="M 157 52 V 111 M 151 105 L 157 111 L 163 105"/>
  <text class="note" x="171" y="86">First element</text>
  <rect class="node" x="5" y="115" width="111" height="68" rx="6"/>
  <text class="label" x="60" y="142" text-anchor="middle">Header</text>
  <text class="note" x="60" y="166" text-anchor="middle">16 bytes</text>
  <rect class="accent" x="120" y="115" width="74" height="68" rx="6"/>
  <text class="label" x="157" y="142" text-anchor="middle">7</text>
  <text class="note" x="157" y="166" text-anchor="middle">1 byte</text>
  <rect class="node" x="198" y="115" width="123" height="68" rx="6"/>
  <text class="label" x="260" y="142" text-anchor="middle">Spare</text>
  <text class="note" x="260" y="166" text-anchor="middle">23 bytes</text>
  <rect class="node" x="325" y="115" width="134" height="68" rx="6"/>
  <text class="label" x="392" y="142" text-anchor="middle">Padding</text>
  <text class="note" x="392" y="166" text-anchor="middle">8 bytes</text>
  <path class="edge" d="M 121 190 V 208 H 320 V 190 M 220 208 V 222"/>
  <text class="label" x="220" y="247" text-anchor="middle">24 bytes reserved by the vector</text>
</svg>
```

Start at `ptr` and follow the arrow. It lands on the byte we pushed. Move one byte to the right and you're in the spare space. That's where `v[1]` tried to read. If we pushed another byte, the length would grow to 2 and that same index would be valid.

For a 24-byte request the [allocator](../../selfhost/src/x64_linux_alloc.qq) picks the 32-byte size class. It groups slots of one size into a larger allocation called a slab. A 16-byte header before the payload records the size class and information about the slab. The whole slot takes 48 bytes. The eight extra bytes at the end belong to the allocator. They don't change the vector's capacity.

The x86-64 and AArch64 Linux allocators [share 13 size classes](../../selfhost/src/linux_slab.qq) from 16 bytes to 64 KiB. Larger requests get separate mappings. When the vector goes out of scope, `use` arranges for it to be closed. The allocator can reuse a freed slot without returning a whole slab to the kernel.

## Handle a missing element

If a missing sample is an ordinary result, write `v?[i]` to ask for an optional. Save Listing 3.4b as `sample.qq`.

```qq run
import std/vec

main() uses io alloc:
 use v=vec.with_cap<byte>(24)
 v.push(7)
 i=args_len()-1
 if b=v?[i]: puts(f"{b}")
 else: puts("no sample")
```

*Listing 3.4b. Decide what to do when the index is outside the vector.*

Let's repeat the two reads. The `--` tells the driver to pass what follows to your program.

```sh
qq run sample.qq
qq run sample.qq -- extra
```

The first run still prints `7`. In the second run, `v?[i]` gives you `none`, so the `else` branch prints `no sample`. The vector has exactly the same length and capacity as before. You've changed what a missing element means to the caller.

## Represent an absent pointer

Do we always have to wait until run time to find a bad read? Save Listing 3.4c as `empty.qq` and run `qq check empty.qq`.

```qq expect-error: E133
main() uses io:
 p *int
 if *p==0: puts("zero")
```

*Listing 3.4c. Leave a non-null pointer uninitialised.*

```text
empty.qq:2:2: error[E133]: uninitialized variable 'p' contains non-null pointer, interface, or fn pointer '*int'
```

Look at the line number. The compiler rejects the declaration on line 2, before we even get to `*p` on line 3. The type `*int` promises a pointer to an integer and we haven't supplied one. If the pointer can be absent, we can use the same idea we used for the missing byte.

```qq run
main() uses io:
 p ?*int=none
 if value=p:
  if *value==0: puts("zero")
 else: puts("absent")
```

*Listing 3.4d. Only dereference a pointer in the branch where it's present.*

Replace the contents of `empty.qq` with Listing 3.4d and run `qq run empty.qq`. This prints `absent`. The `if` would give us a `*int` called `value` only if we had a pointer. Raw pointer operations in trusted code still rely on the programmer to supply valid addresses. Don't rely on a universal null trap.

## Choose what happens at the largest integer

In [Backends and targets](backends-and-targets.md#start-with-a-calculation-and-a-test) you saw a subtraction wrap when a job count fell below zero. Addition can wrap at the other end of the range too. Save Listing 3.4e as `counter.qq` and try to predict the two results before you run `qq test counter.qq`.

```qq test
import std/math

test "counter at its limit":
 limit=0xffff_ffff_ffff_ffff
 assert(limit+1==0)
 assert(math.checked_add_u64(limit,1)==none)
```

*Listing 3.4e. Compare wrapping addition with the checked operation.*

Both assertions pass. Adding 1 to the largest unsigned 64-bit integer gives 0 with `+`. The [checked addition](../../std/math.qq) reports overflow with `none`. The vector makes a different choice. If a capacity calculation would request more bytes than it can represent safely, it takes the allocation failure path.

## Find the operating system boundary

You reserved 24 bytes. How much memory did the allocator ask Linux for? If you have `strace` on x86-64 Linux, let's trace the `slots` executable you verified earlier.

```sh
strace -e trace=mmap,write \
  -o slots.trace ./slots
cat slots.trace
```

You'll still see `7` on your terminal. The `-o` option sends the trace to a file. Look at the second argument to `mmap`. With the v0.8.21 SDK, it was `65536`. Linux mapped 64 KiB of virtual memory for the slab. The vector uses one 48-byte slot in that slab to hold the 24 bytes you reserved.

Find `write(1, "7", 1)`. The first `1` is the file descriptor for standard output. The last `1` is the number of bytes to write. The next call writes the newline. Now repeat both commands with `extra` after `./slots`. The trap message goes to file descriptor 2, standard error.

Does `slots` need a shared library to make those calls? Try `readelf -d slots`. GNU `readelf` reports `There is no dynamic section in this file.` The executable lists no shared libraries to load. This check alone can't tell you whether a library was linked statically.

How does the runtime reach the operating system on each target?

- Direct [x86-64](../../selfhost/src/x64_rt_linux.qq) and [AArch64](../../selfhost/src/a64_linux.qq) Linux builds can use system calls such as `write` and `mmap` without linking libc. The [RISC-V Linux runtime](../../selfhost/src/rv64_rt.qq) also uses system calls, with a separate mapping per allocation.
- Direct [x86-64 Windows](../../selfhost/src/x64_rt_win.qq) imports functions such as `WriteFile` and `HeapAlloc` from the operating system. It doesn't require a separate C runtime for this program.
- Direct [Arm macOS](../../selfhost/src/a64_rt.qq) uses libSystem for functions such as `write`, `malloc` and `free`. A compiler can write a Mach-O executable itself and still depend on a system library.

For a machine without an operating system, start with the [RISC-V example](../../examples/kernel_rv32.qq). Run this from the repository root.

```sh
qq build --freestanding --stack-limit 4096 -t riscv32-raw --verify-output -o kernel.bin examples/kernel_rv32.qq
```

Here `--freestanding` rejects dependencies such as ordinary I/O, allocation, networking, synchronisation and foreign calls. The program writes to a memory-mapped serial port instead. `--stack-limit 4096` asks the compiler to check a stack budget in bytes. The target selects a raw image. To boot it on QEMU's emulated RISC-V board, use the system emulator.

```sh
qemu-system-riscv32 -M virt -bios none -nographic -kernel kernel.bin
```

Look for these two lines on the serial console.

```text
qq-os: hello NS16550A rv32
crc=0xcbf43926
```

The kernel wrote both lines through the serial port. Press Ctrl+A, then `x` to leave QEMU.

## Rules

- Use `qq verify` to ask about the source and `--verify-output` to check the emitted bytes. Test the inputs that reach each branch.
- Use the length for indexing and the capacity for planning growth.
- Handle an expected absence or overflow explicitly.

## Summary

You saw one read succeed, trap or return `none` depending on the input and the kind of indexing you chose. In [Tooling and debugging](tooling-and-debugging.md), we'll inspect a program and stop at a source line while it runs.
