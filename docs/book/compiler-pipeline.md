# From source to executable

A request arrives for `/orders?after=42`. The router only needs `/orders`. How does the compiler know it can give you that part of the string without copying the bytes?

In [Borrowing and views](borrowing-and-views.md#give-the-printer-just-the-name) you gave a ticket printer a view of a passenger's name. Let's follow a similar view through the compiler. By the end of this chapter, you'll be able to point to the step that checks the borrow and the step that puts the string in the executable.

## Start with two requests

Save Listing 3.1a as `route.qq`. Before you run it, try to predict which line of `route` returns each result.

```qq run playground
import std/str

route(target str) str:
 if end=str.index_of_byte(target,'?'): return target[..end]
 target

main() uses io:
 puts(route("/orders?after=42"))
 puts(route("/health"))
```

*Listing 3.1a. Return the part of a request before the query.*

```sh
qq check route.qq
qq run route.qq
```

`qq check` succeeds quietly. `qq run` prints two lines.

```text
/orders
/health
```

1. In the first call, the search finds `?` at byte offset 7. The slice includes bytes 0 through 6, so it leaves out the question mark.
2. In the second call, there's no `?`. We skip the `return` inside the `if` and reach the last expression, `target`. We get the whole string back.

We can explain the result by reading the source. Now let's see what the compiler needs to learn to produce it.

On Linux, `qq run` normally goes through C11 and Clang. The diagram follows the direct x86-64 Linux build we'll try at the end of this chapter.

```svg diagram
<svg viewBox="0 0 438 344">
  <title>How route.qq becomes a Linux executable</title>
  <desc>The loader parses route.qq and its imports. Checking establishes where the result comes from. The backend lowers operations, emits instructions and links the executable.</desc>
  <rect class="node" x="4" y="4" width="164" height="46" rx="7"/>
  <text class="label" x="86" y="33" text-anchor="middle">Load and parse</text>
  <text class="note" x="186" y="33">route.qq and std/str.qq</text>
  <path class="edge" d="M 86 51 V 73 M 80 67 L 86 73 L 92 67"/>
  <rect class="accent" x="4" y="77" width="164" height="46" rx="7"/>
  <text class="label" x="86" y="106" text-anchor="middle">Check</text>
  <text class="note" x="186" y="106">The result borrows target</text>
  <path class="edge" d="M 86 124 V 146 M 80 140 L 86 146 L 92 140"/>
  <rect class="node" x="4" y="150" width="164" height="46" rx="7"/>
  <text class="label" x="86" y="179" text-anchor="middle">Lower</text>
  <text class="note" x="186" y="179">Branch on the search result</text>
  <path class="edge" d="M 86 197 V 219 M 80 213 L 86 219 L 92 213"/>
  <rect class="node" x="4" y="223" width="164" height="46" rx="7"/>
  <text class="label" x="86" y="252" text-anchor="middle">Emit</text>
  <text class="note" x="186" y="252">Instructions and string data</text>
  <path class="edge" d="M 86 270 V 292 M 80 286 L 86 292 L 92 286"/>
  <rect class="accent" x="4" y="296" width="164" height="44" rx="7"/>
  <text class="label" x="86" y="324" text-anchor="middle">Link</text>
  <text class="note" x="186" y="324">A runnable ELF file</text>
</svg>
```

## Read one file at a time

The [loader](../../selfhost/src/load.qq) starts with `route.qq`. The [lexer](../../selfhost/src/lex.qq) turns its bytes into tokens and records where each one came from. The question mark in `'?'` is a byte literal. The question mark in `"/orders?after=42"` is part of a string.

Indentation has tokens too. The lexer keeps a stack of indentation levels. It pushes a level at the start of the body of `route` and pops it before `main`. A dedent has to land on an earlier level.

The [parser](../../selfhost/src/prs.qq) builds an abstract syntax tree from those tokens. The `return` on the same line as the `if` is its whole body. The last `target` is still indented inside `route`.

Now look inside the `return`. When the [expression parser](../../selfhost/src/pexpr.qq) sees `..` just after `[`, it recognises a slice with no lower bound written out. It doesn't yet know the type of `end`.

Parsing also reveals the import. The loader resolves `std/str` to [str.qq](../../std/str.qq) in the standard library and queues that file. It keeps track of files it has seen so two modules can import the same file without declaring everything twice.

## Check both returns

We didn't tell the compiler the type of `end`. How does it know we can use `end` as a slice bound?

The [checker](../../selfhost/src/chk.qq) registers declarations before it checks function bodies. It can now look up `str.index_of_byte`. Its return type is `?uint`. Inside the `if`, the search has succeeded, so the checker infers that `end` has the enclosed type, `uint`. That's the type we need for a byte offset.

Both paths return a `str`. Knowing its type still leaves a question for the caller. Whose bytes will it be reading? Ask the compiler for the ownership summary of `route`.

```sh
qq ownership route route.qq
```

```text
route.route params=[target] return_owning=false return_from=[target] arena_from=[] may_mutate=[]
```

Read `route.route` as the function `route` in the module `route`. Two fields answer our question.

- `return_owning=false` tells us the result doesn't own its storage.
- `return_from=[target]` tells us which argument supplies the bytes. Both the slice and the whole string borrow from `target`.

The [ownership checker](../../selfhost/src/safety.qq) follows moves and borrows along each path through a function. It works out which owned values still need closing on each way out. At a call, it can use a summary like this one to follow a borrow back to the caller.

## Try changing the bytes

What happens if we append another query parameter after calling `route`? We're leaving every byte of `/orders` alone. Save Listing 3.1b as `invalid.qq`. Try to spot the problem before you run `qq check invalid.qq`.

```qq expect-error: E130
import std/str

route(target str) str:
 if end=str.index_of_byte(target,'?'): return target[..end]
 target

main() uses io alloc:
 target=str.buf_from("/orders?after=42")
 path=route(target.as_str())
 target.push("&limit=5")
 puts(path)
```

*Listing 3.1b. Keep a view across an append. This won't compile.*

```text
invalid.qq:11:7: error[E130]: use of 'path' invalidated by mutation of 'target'
invalid.qq:10:2: note: borrow invalidated here
invalid.qq:9:2: note: view declared here
```

Notice that the compiler points at `path` in `puts(path)`. Read the messages from the bottom up to follow the lifetime of the view.

1. On line 9, `as_str` borrows the buffer's bytes. From `return_from=[target]` we know that `route` hands some of those same bytes back to us in `path`.
2. On line 10, `push` appends `&limit=5`. Even though we only append at the end, growing the buffer might move all its bytes.
3. On line 11, `puts` tries to read through the old view. If the bytes moved, that view would still have the old address.

We want to print the original path. Can we finish reading it before the buffer changes? Swap the last two lines of `invalid.qq` as in Listing 3.1c.

```qq run
import std/str

route(target str) str:
 if end=str.index_of_byte(target,'?'): return target[..end]
 target

main() uses io alloc:
 target=str.buf_from("/orders?after=42")
 path=route(target.as_str())
 puts(path)
 target.push("&limit=5")
```

*Listing 3.1c. Finish reading the path while the view is valid.*

Run `qq run invalid.qq` with your fix. This time you get `/orders`. The name `path` is still in scope at the append. What mattered was where you last read through it.

Notice the change in [effects](effects-and-capabilities.md) too. Creating a growable buffer needs `alloc`. Calling `puts` needs `io`. What does `route` itself need? Run `qq ownership route --full route.qq`. The extra line ends in `pure`. Searching and slicing need neither effect. When the checker works out the effects of a function, it includes calls made by implicit cleanup too.

## Turn the checked program into instructions

Lowering makes the work behind an expression explicit. For `route`, think of a test for a present offset followed by two possible returns. On success the string keeps its starting address and gets a shorter length. On failure it keeps both fields. Neither path needs a new buffer.

The self-hosted compiler can emit code straight from the checked tree. That's how the x86-64 Linux backend handles `route`. It also has an optional path that uses a static single assignment (SSA) intermediate representation for selected functions. This path skips functions that return `str`.

We can still use the length alone to see how SSA works. Each instruction gets its own result number. A block of instructions can take parameters, supplied by the branches that lead to it.

Imagine a function that returns just the path length. Both branches could lead to one return block. The branch that found `?` would pass `end` to the block. The other would pass `target.len`. Both happen to be 7 in our example. If the second request were `"/"`, the second branch would pass 1. The block returns the number it receives without having to ask which branch ran.

## Find the link step

On x86-64 Linux, let's build Listing 3.1a and keep the executable.

```sh
qq build --release -t x86_64-linux --timings -o route route.qq
./route
```

The [driver](../../selfhost/src/main.qq) reports `load`, `check`, `emit` and the total time. Loading includes parsing imports. Emission here includes linking.

The [x86-64 backend](../../selfhost/src/x64_gen.qq) starts from reachable functions. It can write a call before it knows the address of the callee. It records the spot to patch, lays out code and data, then fills in the distance from the call to its destination. It does much the same for references to the two string literals.

The executable's entry point runs startup code and hands control to the program. Once again you see `/orders` and `/health`. Where did the query go? If you have the `strings` utility, look for the first request in the executable.

```sh
strings route | grep -F /orders
```

```text
/orders?after=42
```

The whole request made it into the file. By the time `puts` sees the first string, the length is seven. The query is still there, just outside the view.

## Rules

- A successful `qq check` doesn't require a link step.
- For a borrowed result, follow `return_from` back to the argument whose bytes you need.
- Read `emit` timings in light of the target. They can include a linker or a whole C compilation.

## Summary

You followed one slice from a pair of brackets to a pointer and a length. The ownership summary told you why a change in the caller could invalidate the result. Next we'll [give the compiler its own source](self-hosting-and-ddc.md) and see how we can check the result.
