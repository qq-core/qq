# Closures and modules

A meter sent three readings, 72, 80 and 91. How many reached the limit? If each meter has a different rule, pass the rule to the loop.

## Pass a rule to a function

Save this as `meter.qq`. Run `qq test meter.qq` to check the boundary, then `qq run meter.qq` to print the count.

```qq test
count_if(readings const []uint, keep Fn(uint) bool) uint:
 count uint=0
 for n in readings if keep(n): count++
 count

critical(n uint) bool: n>=90

test "include the reading on the limit":
 samples uint[3]=[72,80,91]
 assert(count_if(samples,critical)==1)
 assert(count_if(samples,|n| n>=80)==2)

main() uses io:
 samples uint[3]=[72,80,91]
 limit uint=80
 print_u(count_if(samples,|n| n>=limit))
```

*Listing 1.6a. Counting readings with a callback*

The loop calls `keep` once per reading. Look at the three ways we supplied it with a rule.

1. The function `critical` accepts readings of 90 or more. Only 91 qualifies, so the first assertion expects one reading.
2. The expression `|n| n>=80` defines a small function right at the call. Both 80 and 91 pass, so the second assertion expects two readings.
3. In `main` we get the limit from a variable. The program prints `2`. Change `>=` to `>` in the last line and only 91 counts.

Notice what happens if you rerun the test after that last change. It still passes. It checks two rules, and the one in `main` is a separate expression. Restore `>=` before you continue.

`Fn(uint) bool` takes a `uint` and returns a `bool`. That tells the compiler what type to give `n`. The closure `|n| n>=limit` uses a local from the surrounding function. That's a capture. For a longer body, use braces or put a colon after the closing bar and indent the body.

### Use a stored function pointer

We passed `critical` by name in the first assertion. Can we store it in a variable and pass that instead?

Let's try just that first call. Save this shorter version as `meter.qq` and run `qq check meter.qq`.

```qq expect-error: E116
count_if(readings const []uint, keep Fn(uint) bool) uint:
 count uint=0
 for n in readings if keep(n): count++
 count

critical(n uint) bool: n>=90

test "use a stored rule":
 samples uint[3]=[72,80,91]
 rule fn(uint) bool=critical
 assert(count_if(samples,rule)==1)
```

*Listing 1.6a (with a stored rule). Passing a function pointer where the loop needs a closure*

```text
meter.qq:11:26: error[E116]: argument 2 of 'count_if' expects 'Fn(uint) bool', got 'fn(uint) bool'
```

Look closely at the two types. The only difference in spelling is the capital `F`.

When you pass `critical` by name, qq can turn it into a scoped `Fn` for you. You've already given `rule` the type `fn(uint) bool`. The lowercase `fn` tells you that the function pointer carries no captures.

Change the call to `count_if(samples,|n| rule(n))` and run `qq test meter.qq`. Now the closure captures `rule` and calls it for each reading. The test passes and we still count just one critical reading.

How can you tell whether a call through `rule` can [report an error](optionals-and-errors.md#name-the-errors-a-caller-can-handle)? Look just after `bool`. Our rule declares no errors.

With a compiler built from the current source, you can also store a rule of type `fn(uint) bool!offline`. To skip a reading when that rule reports `offline`, pass `|n| rule(n) catch false` to `count_if`. The published v0.8.21 SDK accepts `fn(uint) bool` and rejects `fn(uint) bool!offline`.

## Where effects count

Here the callback prints a corrected reading. Try removing each `uses io` on the first line in turn.

```qq run playground
visit(n uint, send Fn(uint) void uses io) uses io: send(n)

main() uses io:
 offset uint=2
 visit(79, |n| print_u(n+offset))
```

*Listing 1.6b. Calling a callback that prints*

The first `uses io` allows the callback to print. The second lets `visit` call it. Remove either and you get `E105`. With both, the program prints `81`. For a plain `fn` pointer, qq checks the function's effects where you take the pointer.

## Keep a rule after the call

Suppose you want to build a rule once and call it later. A scoped `Fn` can borrow local variables. How long will the variable `limit` in Listing 1.6c be around? Run `qq check main.qq` and see where the compiler points.

```qq expect-error: E122
at_least(limit uint) Fn(uint) bool: |n| n>=limit
```

*Listing 1.6c. Trying to return a scoped callback*

```text
main.qq:1:37: error[E122]: returned value refers to local or temporary storage (use a 'move' closure with OwnedFn or keep it local)
```

The error points to the opening bar of the closure. While `at_least` runs, the closure can read its parameter `limit`. As soon as `at_least` returns, that parameter is gone. That's just when the caller would like to start using the rule.

Use `move` to give the closure its own state. Here it copies the number. Leave the return type off `at_least` so the compiler can infer the particular type of this closure.

```qq test
at_least(limit uint): move |n uint| { n>=limit }

test "keep the original limit":
 limit uint=80
 high=at_least(limit)
 limit=90
 assert(!high(79))
 assert(high(80))
 assert(high(limit))
```

*Listing 1.6d. Keeping the original limit in a closure*

Which assertion shows that `high` kept 80? The first one rules out 79. The second one accepts 80 even though we've changed the caller's `limit` to 90. The last one passes 90 to the rule as a reading. It passes too.

An owner initialised at its declaration can move into the closure. The closure takes over its cleanup. A borrowed slice, a pointer into the stack or an owner already managed by `use` can't go with it. Effects in the body count when you call it. To use `high` with the earlier loop, pass `|n| high(n)`.

### Choose between two closures

Each `move` expression has its own type. Give both branches a common type with `OwnedFn` when you need to store either result in the same variable.

```qq test
pick(high bool, limit uint) (OwnedFn(uint) bool) uses alloc:
 if high: move |n| { n>=limit }
 else: move |n| { n<limit }

test "switch from high to low readings":
 keep=pick(true,80)
 assert(keep(80))
 keep=pick(false,80)
 assert(!keep(80))
```

*Listing 1.6e. Storing two kinds of closure in one variable*

Write out the type of `keep` in the first assignment. Try `keep OwnedFn(uint) bool=pick(true,80)`. Both rules take a `uint` and return a `bool`. The first accepts 80. The second rejects it.

The parentheses around `OwnedFn(uint) bool` put `uses alloc` on `pick`. Converting to `OwnedFn` allocates storage for the captures. Each call borrows that storage mutably. Replacing `keep` drops the old closure.

### When a rule can fail

Remember the humidity sensor in [Listing 1.4f](optionals-and-errors.md#name-the-errors-a-caller-can-handle)? We're counting readings of 80 percent or more. A reading of 101 reaches the limit too. How do we keep it out of the count?

```qq test
at_least(limit uint) (OwnedFn(uint) bool!high) uses alloc:
 move |n|:
  if n>100: fail high
  n>=limit

test "count valid readings at or above the limit":
 keep=at_least(80)
 samples uint[3]=[79,80,101]
 count uint=0
 for n in samples if keep(n) catch false: count++
 assert(count==1)
```

*Listing 1.6f. Skipping a reading outside the sensor's range*

Notice where `!high` sits. It belongs to the rule. You can call `at_least(80)` without a handler. It's `keep(n)` that can fail.

Run `qq test main.qq`. Only 80 counts. Why did we skip the other two readings?

- For 79, the comparison `n>=limit` gives us `false`.
- For 101, the rule fails with `high` before it reaches the comparison. The caller supplies `false` with `catch false`.

Change `catch false` to `catch true` and run the test again. The assertion fails because we now count 101 too. The result for 79 stays the same. Restore `catch false` to make the test pass.

The published v0.8.21 SDK runs this example. Here `high` is just a tag. To [carry the reading](../../STABILITY.md#typed-error-payloads-evolving) as we did in Listing 1.4f, change `!high` to `!high(uint)` and `fail high` to `fail high(n)`.

With a compiler built from the current source and its matching standard library, the test still passes because `catch false` ignores the number. On the published SDK, `qq check main.qq` reports `E116` on the `move` line. Keep the plain tag on that version.

## Import a module

Each `.qq` file is a module. In the same directory, `limits.qq` can supply `limits.count_if` without an import. Standard library modules work this way too. An explicit import lets you choose the name.

```qq run
import std/str as text

main() uses io:
 raw=text.trim(" 80\n")
 limit=text.parse_u64_strict(raw) catch { badint: return }
 print_u(limit)
```

*Listing 1.6g. Giving an imported module a local name*

This prints `80`. Use `import std/str: trim, parse_u64_strict` to call those functions by their short names. A wildcard like `import std/str.*` brings in the visible names. Two wildcard imports that supply the same name give `E118` when you use it.

### Find a function in the standard library

Why did we call `trim` before parsing the number? Let's see what the parser accepts. If you remember what a function does but forget its name, start with `qq find`.

```sh
qq find "strict unsigned decimal"
qq doc std/str.parse_u64_strict
```

Look for `parse_u64_strict` in the search results. You'll see a filename, `std/str.qq`, and a line number. To ask about one function, take the module path `std/str` and add a dot and the function name. The alias `text` belongs to our program.

The signature is `parse_u64_strict(s str) uint!badint`. The note says the parser rejects whitespace.

Try replacing the assignment to `raw` with `raw=" 80\n"` and run it again. This time there's no output. The space and newline reach the parser. It reports `badint`, so the handler returns from `main` before we print anything. Restore the call to `trim` and you'll see `80` again.

If you already know the module, try `qq doc --compact std/str` to browse its names. On the published v0.8.21 SDK the last line tells you how to list all the signatures. The current compiler also suggests looking up one symbol. Both accept `qq doc std/str.parse_u64_strict`.

## Share the loop between projects

Start in an empty directory. These commands create a library and an app, each with its own `qq.toml`.

```sh
qq init --lib limits
qq init meter
```

Create a third `qq.toml` in the directory where you ran those commands.

```toml
[workspace]
members = ["limits", "meter"]
```

Membership lets you test both packages together. It still leaves a question open. Which package needs the other?

```svg diagram
<svg viewBox="0 0 396 182">
  <title>The workspace contains meter and limits. Only meter depends on limits.</title>
  <rect class="node" x="104" y="5" width="188" height="42" rx="6"/>
  <text class="label" x="198" y="31" text-anchor="middle">workspace qq.toml</text>
  <path class="edge" d="M198 47 V66 H70 V106 M198 66 H326 V106"/>
  <text class="note" x="198" y="84" text-anchor="middle">members</text>
  <rect class="node" x="6" y="106" width="128" height="44" rx="6"/>
  <rect class="accent" x="262" y="106" width="128" height="44" rx="6"/>
  <text class="label" x="70" y="133" text-anchor="middle">meter</text>
  <text class="label" x="326" y="133" text-anchor="middle">limits</text>
  <path class="edge" d="M134 128 H257 M250 121 L257 128 L250 135"/>
  <text class="note" x="198" y="117" text-anchor="middle">depends on</text>
  <text class="note" x="70" y="172" text-anchor="middle">application</text>
  <text class="note" x="326" y="172" text-anchor="middle">library</text>
</svg>
```

Follow the arrow from `meter` to `limits`. The app calls the library. Add the dependency to the app by appending this to `meter/qq.toml`. The path starts at the app's manifest.

```toml
[deps]
limits = { path = "../limits" }
```

Top-level functions are public by default. Use `_count_if` for a file helper or `pkg count_if` to share it across the package. The nearest `qq.toml` defines the package's source tree. A nested package has its own boundary.

Split Listing 1.6a at `main()` and replace the generated files.

- Put everything before `main()`, including the test, in `limits/src/lib.qq`. Keep `count_if` public.
- Start `meter/src/main.qq` with `import limits/lib as limits` on its own line. Put `main()` and its body below it. Change the call to `limits.count_if(samples,|n| n>=limit)`.

Run the test from the workspace root, then run the app from its own directory.

```sh
qq sync
qq sync --locked
qq pkg-verify
qq test --workspace
cd meter
qq run
```

The test runs in `limits`. The app still prints `2`. From `meter`, run `qq doc --compact --all ../limits/src/lib.qq`. Find `count_if` and check which type it expects for `keep`. For a local module, give `qq doc` the path to its source file.

Prefix the library function with `pkg`, then run `qq check` in `meter`. The call fails with `E113` because the app is a separate package. Remove `pkg` before continuing.

### Check the lockfile

`qq sync` resolves dependencies and writes one shared `qq.lock` at the root. Each pin includes a hash of the package tree and a summary of its effects. Commit the lockfile with the manifests.

Try changing `count uint=0` to `count uint=1` in the library. From `meter`, `qq run` now prints `3`. A path dependency sees local changes immediately. Run `qq sync --locked` and it reports drift. It checks the pins without fetching packages or rewriting the lockfile. Restore the zero and try again.

For a change you want to keep, run `qq sync` and review the diff. Use `[dev-deps]` for packages only your tests import. Those dependencies also go in the lockfile.

## Link a C library

qq already has `math.ceil`. To see how a C binding works, call the same operation in the system maths library. This example uses Linux with Clang and libm.

Run `qq init rounded` outside the workspace. Append this to `rounded/qq.toml`. Leave off the `lib` prefix and file extension.

```toml
[link]
libs = ["m"]
```

Replace `rounded/src/main.qq` with this file.

```qq check
extern "ceil" ceiling(x f64) f64 uses mem
main() uses mem io:
 print_f(ceiling(79.25))
```

*Listing 1.6h. Calling the C library's ceiling function*

`ceil` is the C symbol. `ceiling` is the local name. Check the signature against the C header. The call requires `mem` and printing requires `io`. In `rounded`, `qq check` checks the declaration and its use. Run `qq run -t native` to compile, link and print `80`.

Run `qq safety --json` and look for `"libs":["m"]` under `native_link`. This tells you what the package requested. On Linux, `qq run -t native` already links the maths library. You'd still see `80` if you left out the whole `[link]` table. Keeping the table with just `libs = []` gives you `link_empty` instead.

What happens if you ask for a library you don't have? Change `"m"` to `"qq_demo_missing"` in `qq.toml`. Run `qq check`, then `qq safety --json`. The check passes and the report shows the new name. Now run `qq run -t native`. The linker can't find `-lqq_demo_missing`. Restore `"m"` and run the program again to get `80`.

The `[link]` table also accepts `search` directories, `pkg_config` names, `c_sources` and `include_dirs`.

### Review a dependency

So far the declaration belongs to the application. Suppose you move the binding and its link settings into a library named `rounded`. The application now has two decisions to make.

- The link inputs and foreign declaration need an `extern` grant. Check which code the library asks you to link.
- The `uses mem` declaration needs a separate `mem` grant. Check how the library calls the function and what it assumes about the C signature.

If you've reviewed the library and decided to grant both, put this in the application's manifest.

```toml
[allow-unsafe]
rounded = ["extern", "mem"]
```

See [the specification](../../SPEC.md#ecosystem--package-manager) for dependency permissions. The [stability guide](../../STABILITY.md) tracks the evolving workspace and link settings.

## Rules

- Pass a scoped `Fn` when the callback only needs to last for the call. Return a `move` closure when it needs to keep state.
- Use `OwnedFn` when different closures need a common storage type.
- Use `qq find` to look for a standard library function and `qq doc` to read its signature and notes.
- List workspace members in the root manifest. List a dependency in the package that calls it. Review the lockfile when you change either one.

## Summary

You started with a loop and passed it three different rules. Then you moved the loop into a library so another program could use it. You also saw how a closure keeps a value after its creator returns.

What happens when the value owns storage that someone has to free? In Part II, we'll follow a passenger's name through a ticket printer and see [who takes care of cleanup](ownership-and-cleanup.md).
