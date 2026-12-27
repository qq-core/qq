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

It prints `2`. The loop calls `keep` once per reading. The body runs for 80 and 91. Change `>=` to `>` in the last line and only 91 counts.

`Fn(uint) bool` takes a `uint` and returns a `bool`. That tells the compiler what type to give `n`. The closure `|n| n>=limit` uses a local from the surrounding function. That's a capture. For a longer body, use braces or put a colon after the closing bar and indent the body.

A compatible named function like `critical` can fill a scoped `Fn` parameter directly. Lowercase `fn(uint) bool` is an infallible function pointer without captures. If you've already stored the pointer as `rule fn(uint) bool=critical`, pass `|n| rule(n)` to `count_if`.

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

A scoped `Fn` can borrow local variables. Here `limit` lives on the stack. Returning the callback would let it read `limit` after `at_least` returns, so the compiler rejects it.

```qq expect-error: E122
at_least(limit uint) Fn(uint) bool: |n| n>=limit
```

*Listing 1.6c. Trying to return a scoped callback*

```text
main.qq:1:37: error[E122]: returned value refers to local or temporary storage (use a 'move' closure with OwnedFn or keep it local)
```

Use `move` to give the closure its own state. Here it copies the number. The compiler infers a distinct result type for this closure.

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

The parentheses put `uses alloc` on `pick`. Converting to `OwnedFn` allocates storage for the captures. Each call borrows that storage mutably. Replacing `keep` drops the old closure. The current `OwnedFn` accepts numeric and boolean arguments and returns a number, a boolean or `void`. Handle errors inside the closure before converting it.

## Import a module

Each `.qq` file is a module. In the same directory, `limits.qq` can supply `limits.count_if` without an import. Standard library modules work this way too. An explicit import lets you choose the name.

```qq run
import std/str as text

main() uses io:
 raw=text.trim(" 80\n")
 limit=text.parse_u64_strict(raw) catch { badint: return }
 print_u(limit)
```

*Listing 1.6f. Giving an imported module a local name*

This prints `80`. Use `import std/str: trim, parse_u64_strict` to call those functions by their short names. A wildcard like `import std/str.*` brings in the visible names. Two wildcard imports that supply the same name give `E118` when you use it.

Top-level functions are public by default. Use `_count_if` for a file helper or `pkg count_if` to share it across the package. The nearest `qq.toml` defines the package's source tree. A nested package has its own boundary.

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

Membership lets you test both packages together. To let the app use the library, append this to `meter/qq.toml`. The path starts at the app's manifest.

```toml
[deps]
limits = { path = "../limits" }
```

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

The test runs in `limits`. The app still prints `2`. Prefix the library function with `pkg`, then run `qq check` in `meter`. The call fails with `E113` because the app is a separate package. Remove `pkg` before continuing.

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

*Listing 1.6g. Calling the C library's ceiling function*

`ceil` is the C symbol. `ceiling` is the local name. Check the signature against the C header. The call requires `mem` and printing requires `io`. In `rounded`, `qq check` checks the declaration and its use. Run `qq run -t native` to compile, link and print `80`.

The `[link]` table also accepts `search` directories, `pkg_config` names, `c_sources` and `include_dirs`. Run `qq safety --json` and look under `native_link` to see what packages requested. Here the declaration belongs to the application. Move it and its link settings into a dependency and the application has two decisions to make. The link inputs and foreign declaration need an `extern` grant. The `uses mem` declaration needs a separate `mem` grant. If you've reviewed a package named `rounded` and decided to grant both, put `rounded = ["extern", "mem"]` under `[allow-unsafe]` in the application's manifest.

See [the specification](../../SPEC.md#ecosystem--package-manager) for dependency permissions. The [stability guide](../../STABILITY.md) tracks the evolving workspace and link settings.

## Summary

Pass a scoped `Fn` when the callback only needs to last for the call. Return a `move` closure when it needs to keep state. Reach for `OwnedFn` when different closures need a common storage type.

You started with one file. Now the loop, its tests and its callers can live in separate packages. When you change the library, run the workspace tests and check the lockfile. That way you see both who uses your code and what they rely on.
