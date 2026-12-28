# Effects and capabilities

You can count readings in a program with no screen, no clock and no network. You can also print the count to a terminal or send it to another machine. Keeping the counting function separate lets you use it in all three places.

An effect describes an operation a function can perform. A public function's `uses` list tells callers which effects they need to allow. Let's start with a call where it's easy to miss one.

## Follow an effect through a call

```qq expect-error: E105
pkg announce(n uint): print_u(n)
report(n uint): announce(n)
```

*Listing 1.5a. Missing the effect of a helper*

Save this as `main.qq` and run `qq check main.qq`.

```text
main.qq:2:1: error[E105]: function 'report' performs undeclared effect(s): io
main.qq:1:23: note: calling builtin 'print_u' requires io (via report -> announce)
```

Notice that the error points at `report`, even though `announce` does the printing. The compiler infers effects for a `pkg` helper, for a file-private helper whose name starts with `_` and for a `test` block. The public function `report` has to declare the effect it gets from `announce`.

```qq run playground
pkg announce(n uint): print_u(n)
report(n uint) uses io: announce(n)
main() uses io: report(2)
```

*Listing 1.5b. Following output through two calls*

This prints `2`. Follow the calls from left to right. To find the effect the caller needs, start on the right.

```svg diagram
<svg viewBox="0 0 406 120">
  <title>main calls report, which calls announce, which calls print_u. All require io.</title>
  <rect class="node" x="5" y="16" width="73" height="40" rx="5"/>
  <rect class="node" x="106" y="16" width="73" height="40" rx="5"/>
  <rect class="accent" x="207" y="16" width="90" height="40" rx="5"/>
  <rect class="node" x="325" y="16" width="76" height="40" rx="5"/>
  <path class="edge" d="M78 36 H102 M96 30 L102 36 L96 42 M179 36 H203 M197 30 L203 36 L197 42 M297 36 H321 M315 30 L321 36 L315 42"/>
  <text class="label" x="41" y="41" text-anchor="middle">main</text>
  <text class="label" x="142" y="41" text-anchor="middle">report</text>
  <text class="label" x="252" y="41" text-anchor="middle">announce</text>
  <text class="label" x="363" y="41" text-anchor="middle">print_u</text>
  <text class="note" x="41" y="78" text-anchor="middle">uses io</text>
  <text class="note" x="142" y="78" text-anchor="middle">uses io</text>
  <text class="note" x="252" y="78" text-anchor="middle">inferred</text>
  <text class="note" x="363" y="78" text-anchor="middle">io</text>
  <path class="edge" d="M363 96 H41 M48 89 L41 96 L48 103"/>
</svg>
```

Save the working version as `main.qq`. Run `qq cost --fn report --json main.qq` and look for `"inferred_effects":["io"]`. You can ask the same question about a longer chain without reading every function by hand.

## Separate allocating from printing

Suppose the screen needs the words `2 readings`. Building that line and writing it are separate operations.

```qq run
message(n uint) Buf uses alloc: f"{n} readings"

show(n uint) uses io alloc:
 text=message(n)
 puts(text)

main() uses alloc io: show(2)
```

*Listing 1.5c. Building a line and writing it*

You'll see `2 readings`. The call to `message` builds the line in a buffer and needs `alloc`. You could call it in a test without printing anything. The call to `puts` needs `io`. Since `show` does both jobs, it declares both effects. At the end of `show`, qq closes `text` for you.

When all you need is a number, `print_u(n)` only needs `io`. Pick the version that produces the output you need. An effect describes what the function may do. It won't tell you how many allocations occurred on a particular run.

## Put the clock and the random source at the edge

You want one reading in ten for a spot check. If you can supply the draw yourself, you can test both outcomes without waiting for luck.

```qq test
selected(draw uint) bool: draw<10

test "take the first ten of a hundred possible draws":
 count=0
 for i..100 if selected(i): count++
 assert(count==10)
 assert(selected(9) && !selected(10))
```

*Listing 1.5d. Testing the sampling rule without a clock*

The test tries every draw from 0 to 99. The last assertion tells us precisely where to stop accepting readings. We can change the rule and run the test as often as we like.

### Which effect does a clock need?

Now let's record when we took the sample. You might expect the module name to go in the effect list. Try this with `qq check main.qq`.

```qq expect-error: E101
import std/time

timestamp() time.Instant uses io time: time.now()
```

*Listing 1.5e. Putting a module name in the effect list*

```text
main.qq:3:1: error[E101]: unknown effect 'time'
```

The import tells qq where to find `now`. Its declaration tells you which effect it needs. Reading the clock uses `io`, so remove just the second name after `uses`.

```qq check
import std/time

timestamp() time.Instant uses io: time.now()
```

*Listing 1.5f. Declaring the effect of reading the clock*

Check the file again. The effect list now has just `io`. Notice that we still need `time` in two places on line 3. It tells us where to find the result type and the function that supplies it.

### Draw a number

Let's take a reading from the clock and get a random draw. You can check the following function without making either call.

```qq check
import std/time
import std/rand

sample() (time.Instant,uint)!rand uses io:
 now=time.now()
 r=rand.seed_os()?
 (now,r.below(100))
```

*Listing 1.5g. Taking a timestamp and drawing a number*

Read the signature in three pieces.

- `(time.Instant,uint)` gives you the time and a draw from 0 to 99 on success.
- `!rand` names an error. The operating system can fail to supply a seed. The `?` after `seed_os()` passes that error on.
- `uses io` covers both reading the clock and asking for the seed.

Just as with `time`, you won't find `rand` in the effect list.

`time.now()` reads a monotonic clock suitable for elapsed time. For a wall-clock timestamp, `time.unix_ms()` can fail with `badtime`. If you need repeatable draws in a test, initialise a generator with a fixed seed.

```qq test
import std/rand

test "replay the same draws":
 a=rand.rng(37)
 b=rand.rng(37)
 for i..64:
  n=a.below(100)
  assert(n<100)
  assert(n==b.below(100))
```

*Listing 1.5h. Replaying a sequence from a seed*

With `rand.rng(37)` the generator gets its initial state from you. The same sequence of calls in this test gives the same draws. The [stability guide](../../STABILITY.md#standard-library-module-status) lists `time` and `rand` as evolving.

## Ask for the operation you need

For a network service, looking up the local port of a TCP socket uses `net`. Writing that number to the terminal adds `io`. Checking this example won't open a socket.

```qq check
port(fd int) int uses net: tcp_local_port(fd)

show_port(fd int) uses net io:
 print_i(port(fd))
```

*Listing 1.5i. Separating a socket query from output*

A `uses` list lets the compiler check calls. The operating system still decides whether a network operation succeeds. A function that can fail needs its own way to report that failure.

Here are four more effects you'll see when reading systems code.

- `state` covers ordinary access to a mutable global, including reading it or taking its address.
- `sync` covers operations such as loading an atomic counter or locking a mutex.
- `panic` covers a call to `trap()`. A function can still hit a bounds check without declaring `panic`.
- `mmio` marks low-level operations such as access to memory-mapped devices.

Try `qq cost --fn message --json main.qq` on Listing 1.5c. You'll see `"inferred_effects":["alloc","div"]`. Formatting a number can involve division. The compiler reports `div` for information, so you can leave it out of the declaration.

### Count across calls

```qq run
mut reports=0

record() uses state:
 reports++

main() uses state io:
 record()
 print_u(reports)
```

*Listing 1.5j. Updating a global counter*

`record` changes a global. `main` calls it and reads that same global to print `1`. Adding `state` to a signature doesn't arrange for two threads to take turns. If all you need is a shared counter, use an atomic operation.

```qq test
import std/sync

mut _reports=sync.atomic(0)

next_number() uint uses sync: _reports.add(1)

test "take the next number":
 assert(next_number()==0)
 assert(next_number()==1)
```

*Listing 1.5k. Taking a number with one atomic operation*

`add(1)` returns the previous value. Here qq recognises a direct atomic operation on a file-private `sync.Atomic` in the same file. The receiver needs `sync` alone. This exception doesn't apply to an ordinary global integer.

## Keep raw memory out of the caller

Suppose a function wants the second byte of a packet. What does its argument tell it about the packet's length?

```qq expect-error: E105
second(p const *byte) byte: p[1]
```

*Listing 1.5l. Indexing a pointer without a length*

```text
main.qq:1:1: error[E105]: function 'second' performs undeclared effect(s): mem
main.qq:1:29: note: raw pointer indexing requires mem
```

`const *byte` lets you read one byte with `*p`. It carries no length for the next byte. Adding `uses mem` would pass the responsibility for that access up to the caller. Instead, take a slice and give the caller a useful result for a short packet.

```qq test
second(packet const []byte) ?byte: packet?[1]

test "a packet needs a second byte":
 assert(second("A")==none)
 assert(second("AB")=='B')
```

*Listing 1.5m. Checking the index through a slice*

We can now check the entire operation without a raw pointer. If you do need a `trust` block, it masks only `mem`. Other effects, including allocation and output, still reach the caller. The [memory access rules](../../SPEC.md#memory-access-and-trust) in the specification list the operations that require `mem`.

## Who closes the buffer?

Let's go back to Listing 1.5c. This time `main` builds the line and `show` just calls `puts`. Can we leave `alloc` off `show` now?

```qq expect-error: E105
message(n uint) Buf uses alloc: f"{n} readings"

show(text Buf) uses io: puts(text)

main() uses alloc io:
 text=message(2)
 show(text)
```

*Listing 1.5n. Passing the buffer to `show`*

Save the program as `main.qq` and run `qq check main.qq`. Which part of `show` needs `alloc`?

```text
main.qq:3:1: error[E105]: function 'show' performs undeclared effect(s): alloc
main.qq:3:6: note: implicit cleanup calling 'str.Buf.close' requires alloc
```

The note points at the parameter `text`. Passing a `Buf` by value makes `show` responsible for closing it. The call to `close` needs `alloc` even though `main` built the line.

We only need to read the line. Let's change the parameter type to `str` and leave the buffer in `main`.

```qq run
message(n uint) Buf uses alloc: f"{n} readings"

show(text str) uses io: puts(text)

main() uses alloc io:
 text=message(2)
 show(text)
```

*Listing 1.5o. Borrowing the line for one call*

Save this version and try `qq run main.qq`. It prints `2 readings`. Now `show` borrows the text and `main` closes the buffer. Run `qq cost --fn show --json main.qq`. You'll see `"inferred_effects":["io"]`.

What if you want `show` to take the buffer? Change its parameter back to `text Buf` and give it `uses io alloc`. The output stays the same. Run the cost command again. This time you'll see `"inferred_effects":["alloc","io"]` because `show` closes the buffer.

### What if the type changes?

Let's keep the first of two labels and let the second one go. Use the same `keep_first` helper with numbers and then with buffers. Which call to `keep_first` needs `alloc`?

```qq expect-error: E105
import std/str

keep_first<T>(first, spare T) T: first

label(left, right str.Buf) str.Buf: keep_first(left,right)

main() uses alloc io:
 print_u(keep_first(2,9))
 text=label(str.buf_from("Cocoa"),str.buf_from("Pip"))
 puts(text)
```

*Listing 1.5p. Returning one value and leaving the other for cleanup*

Save the program as `main.qq` and run `qq check main.qq`.

```text
main.qq:5:1: error[E105]: function 'label' performs undeclared effect(s): alloc
main.qq:5:37: note: calling 'keep_first' requires alloc
```

The call with `2` and `9` returns a number. Neither number needs cleanup. When `label` passes two buffers, `keep_first` returns the first one and closes the spare. Closing a buffer requires `alloc`, even though both buffers were created in `main`. The effect reaches `label` through the call, so add `uses alloc` to `label`.

```qq run
import std/str

keep_first<T>(first, spare T) T: first

label(left, right str.Buf) str.Buf uses alloc: keep_first(left,right)

main() uses alloc io:
 print_u(keep_first(2,9))
 text=label(str.buf_from("Cocoa"),str.buf_from("Pip"))
 puts(text)
```

*Listing 1.5q. Declaring the cleanup effect at the caller*

Run `qq run main.qq`. You'll see `2` and then `Cocoa`. Now run `qq cost --fn keep_first --json main.qq`. Find the two versions of `keep_first` in `functions`. The one ending in `<uint>` has an empty `inferred_effects` list. The one ending in `<Buf>` lists `alloc`. The generic helper's signature can stay the same for both. The returned buffer belongs to `main`. See [deciding where cleanup belongs](ownership-and-cleanup.md#decide-where-cleanup-belongs) for what happens when `text` goes out of scope.

If `keep_first` itself did some printing, it would also need `uses io`. That effect would apply to both calls. The cleanup effect depends on the type of the value left behind.

## Rules

- Declare effects on public functions and interface methods. Follow the calls and account for cleanup. If a helper takes a type argument, check what closing that type requires.
- Read `!` for what can go wrong and `uses` for what the function can do along the way.
- Keep a decision separate from the clock, random draw or other input it depends on. Then you can test the decision with values you choose.

## Summary

You followed `io` through a helper and `alloc` through cleanup. You saw how the cleanup effects of a generic call depend on the type of its argument. You also replaced a raw pointer with a slice and gave the caller a way to handle a short packet.

So far we've called a function by name. Next we'll [pass the rule itself to a loop](closures-and-modules.md) and see how the caller accounts for a callback's effects.
