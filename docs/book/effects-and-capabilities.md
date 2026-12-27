# Effects and capabilities

You can count readings in a program with no screen, no clock and no network. You can also print the count to a terminal or send it to another machine. Keeping the counting function separate lets you use it in all three places.

An effect describes an operation a function can perform. A `uses` list tells callers which effects the function allows. Let's start with a call where it's easy to miss one.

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

`message` produces an owned buffer and needs `alloc`. You could call it in a test without printing anything. `show` calls `message` and then `puts`, so it declares both effects. `text` closes at the end of `show`. Cleanup counts towards a function's effects too. In a generic function that drops a value of type `T`, the compiler can work out the cleanup effects once it knows `T`. Those effects reach the caller.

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

Now we need a clock and a source of draws. This listing is for `qq check`. It declares a function without calling the operating system during the check.

```qq check
import std/time
import std/rand

sample() (time.Instant,uint)!rand uses io:
 now=time.now()
 r=rand.seed_os()?
 (now,r.below(100))
```

*Listing 1.5e. Taking a timestamp and drawing a number*

Read the signature in three pieces. Success gives you a time and a number. `!rand` says the operating system can fail to supply a seed. `uses io` covers reading the clock and asking for that seed. `time` and `rand` are module names. Neither is an effect you can put after `uses`.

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

*Listing 1.5f. Replaying a sequence from a seed*

With `rand.rng(37)` the generator gets its initial state from you. The same sequence of calls in this test gives the same draws. The [stability guide](../../STABILITY.md#standard-library-module-status) lists `time` and `rand` as evolving.

## Ask for the operation you need

For a network service, looking up the local port of a TCP socket uses `net`. Writing that number to the terminal adds `io`. Checking this example won't open a socket.

```qq check
port(fd int) int uses net: tcp_local_port(fd)

show_port(fd int) uses net io:
 print_i(port(fd))
```

*Listing 1.5g. Separating a socket query from output*

A `uses` list lets the compiler check calls. The operating system still decides whether a network operation succeeds. A function that can fail needs its own way to report that failure.

Here are four more effects you'll see when reading systems code.

- `state` covers ordinary access to a mutable global, including reading it or taking its address.
- `sync` covers operations such as loading an atomic counter or locking a mutex.
- `panic` covers a call to `trap()`. A function can still hit a bounds check without declaring `panic`.
- `mmio` marks low-level operations such as access to memory-mapped devices.

The compiler also tracks `div` for information. You can see it in a cost report without having to declare it at the public boundary.

### Count across calls

```qq run
mut reports=0

record() uses state:
 reports++

main() uses state io:
 record()
 print_u(reports)
```

*Listing 1.5h. Updating a global counter*

`record` changes a global. `main` calls it and reads that same global to print `1`. Adding `state` to a signature doesn't arrange for two threads to take turns. If all you need is a shared counter, use an atomic operation.

```qq test
import std/sync

mut _reports=sync.atomic(0)

next_number() uint uses sync: _reports.add(1)

test "take the next number":
 assert(next_number()==0)
 assert(next_number()==1)
```

*Listing 1.5i. Taking a number with one atomic operation*

`add(1)` returns the previous value. Here qq recognises a direct atomic operation on a file-private `sync.Atomic` in the same file. The receiver needs `sync` alone. This exception doesn't apply to an ordinary global integer.

## Keep raw memory out of the caller

Suppose a function wants the second byte of a packet. What does its argument tell it about the packet's length?

```qq expect-error: E105
second(p const *byte) byte: p[1]
```

*Listing 1.5j. Indexing a pointer without a length*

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

*Listing 1.5k. Checking the index through a slice*

We can now check the entire operation without a raw pointer. If you do need a `trust` block, it masks only `mem`. Other effects, including allocation and output, still reach the caller. The [specification](../../SPEC.md#declarations) lists the operations that require `mem`.

## Summary

Declare effects on public functions and interface methods. Follow the calls through private helpers and cleanup. A return type tells you what comes back, including possible errors. The effect list tells you what the function can do along the way.

So far we've called a function by name. Next we'll [pass the rule itself to a loop](closures-and-modules.md) and see how the caller accounts for a callback's effects.
