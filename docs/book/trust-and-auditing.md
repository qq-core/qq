# Trust and auditing

Your ferry ticket has a two-byte seat code. In `1A`, the second byte tells the printer which letter to print. If the reader stops after `1`, how do you keep the printer from reading past the end?

## Keep the length with the bytes

A `str` gives you the bytes and their length together. Check the length before reading the second byte. A code of any other length gives you `none`.

```qq test
letter(code str) ?byte:
 if code.len!=2: return none
 code[1]

test "two bytes per seat":
 assert(letter("1A")=='A')
 assert(letter("1")==none)
 assert(letter("10A")==none)
```

*Listing 2.6a. Read a fixed-width seat code*

Start in an empty directory and save this as `checked.qq`. Run `qq test checked.qq`, then `qq verify --no-tests --json checked.qq`. Find the entry for `letter`. It says `"kind":"bounds"` and `"status":"proved"`. The only way to reach `code[1]` is with exactly two bytes.

The test tries three inputs. The proof covers the index for every input that reaches it. You'd still need a separate check if the second byte had to be a letter from A to F.

## What changes when you take a pointer?

Suppose you're reviewing a low-level helper that takes a pointer to the first byte. A `const *byte` lets you read `*p`. How many more bytes can you read? The pointer type doesn't say.

```qq expect-error: E105
_second(p const *byte) byte uses mem: p[1]

letter(code str) ?byte:
 if code.len!=2: return none
 _second(code.ptr)
```

*Listing 2.6b. Pass the pointer to a raw read*

You get `error[E105]: function 'letter' performs undeclared effect(s): mem`. The note points to `code.ptr`. Taking the raw pointer needs `mem`. So does calling `_second`, which declares that effect for its indexed read. The compiler won't add a missing `mem` effect for you with `--fix`.

Adding `uses mem` to `letter` would pass that responsibility on to its callers. For the ticket printer, keep Listing 2.6a. When you do need a raw primitive, keep it private and make the wrapper check everything the primitive needs.

```qq check
_second(p const *byte) byte uses mem: p[1]

letter(code str) ?byte:
 if code.len!=2: return none
 trust {_second(code.ptr)}
```

*Listing 2.6c. Keep the raw read behind one length check*

Read the `trust` block as a promise you have to justify. Here `code` still refers to two readable bytes. The pointer starts at the first byte and stays valid for the call. `_second` copies one byte out without storing or returning the pointer. If someone changes the helper to read a third byte, the length check no longer justifies the call.

`trust` masks the `mem` effect at that boundary. Other effects such as `alloc` and `io` still count. Save Listing 2.6c as `wrapped.qq` and run `qq sigs wrapped.qq`. You'll see `[trust]` beside the public `letter` function.

## Find the work left to review

Run both reports on the wrapper.

```sh
qq safety --json wrapped.qq
qq verify --no-tests --json wrapped.qq
```

The safety report shows one block in `unsafe_blocks` and one explicit declaration in `uses_mem`. Look at `reachable_trust_sites`. It lists two functions. Start with `letter`, where the check lives, then follow the call to `_second`, where the pointer is indexed.

A condition the verifier tries to establish is called an *obligation*. The length check in Listing 2.6a let it prove a bounds obligation. The raw read in Listing 2.6c gave it no bounds obligation at all. Run `qq safety --require-proved wrapped.qq`. It succeeds with zero proofs. The flag rejects unknown or assumed obligations. It can't supply a missing length for a pointer.

Try `qq safety --max-trust 0 wrapped.qq`. That fails because it counts the block itself. The limit also applies to loaded dependencies and standard library modules.

## Follow a call into the standard library

You can keep raw memory operations in the core library even when your program builds a string one byte at a time.

```qq run
import std/str

main() uses alloc io:
 use seat=str.buf_new()
 seat.push_byte('1')
 seat.push_byte('A')
 puts(seat.as_str())
```

*Listing 2.6d. Build the seat code with a standard library buffer*

Save this as `buffer.qq`. It prints `1A`. Run `qq safety --json buffer.qq`. The `root_unsafe_blocks` count is zero. The requested file contains no `trust` blocks. The total `unsafe_blocks` includes the modules it imports, even code this program doesn't call.

Find `str.Buf.push_byte` in `reachable_trust_sites`. If the buffer is full, it reserves space first. It writes one byte through the raw pointer and only then increases the length. You'll also see `str.Buf.close` because `use` arranges cleanup. Your program can use both operations without taking a raw pointer itself.

## Check a dependency before granting access

You can try a dependency change with two local projects. From the directory containing `checked.qq`, create both projects.

```sh
qq init --lib tickets
qq init ferry
```

Replace `tickets/src/lib.qq` with Listing 2.6a. From `ferry`, run `qq add ../tickets`. Replace `src/main.qq` with two lines. Put `import tickets/lib` on the first line and `main(): assert(lib.letter("1A")=='A')` on the second.

Run these commands from `ferry`.

```sh
qq check src/main.qq
qq pkg-audit
```

You'll see `No package capabilities required.` Now replace `../tickets/src/lib.qq` with Listing 2.6c. The app sees the edit immediately because this is a local path dependency. Run `qq pkg-audit` again.

```text
tickets mem (missing grant)
  src/lib.qq:1  lib._second
  src/lib.qq:5  lib.letter
tickets trust (missing grant)
  src/lib.qq:5  lib.letter
```

The public signature still accepts a `str` and returns a `?byte`. What changed is the code you're being asked to trust. `qq pkg-audit` lists the capabilities needed by reachable dependency code. The command succeeds even when its text report lists missing grants. Use `qq pkg-audit --json` for the package, capability and `required_by` source locations. Run `qq check src/main.qq` and you'll get `E105` for the missing permission.

Try `qq pkg-verify` before updating the lock. It reports `drift:tickets` because the source has changed since you pinned it.

Only the application can grant permission. To try the reviewed wrapper, add this table to `qq.toml` in the current directory.

```toml
[allow-unsafe]
tickets = ["trust", "mem"]
```

Update the local pin and check the result.

```sh
qq add ../tickets
qq pkg-verify
qq check src/main.qq
qq pkg-audit
qq safety --json src/main.qq
```

Both capabilities now say `granted`. The application still has zero `root_unsafe_blocks`. The dependency contributes one `trust` block.

Each dependency name needs its own grant, including indirect dependencies. Leave out a name to deny all four capabilities. The other two are `extern` for foreign declarations and `mmio` for memory-mapped I/O. Package commands such as `qq add` also check unused source files. Check the rest of the package too before granting access.

For this printer you can remove both permissions. Restore Listing 2.6a, remove the `[allow-unsafe]` table and repeat the five commands above. Check the changes to `qq.toml` and `qq.lock` together.

## Read an assumption

Go back to the directory containing `checked.qq`. What if the number of seats comes from a library written in another language? You can check its declaration without linking or running the library.

```qq check
extern seat_count() uint uses mem ens ret<=40

count() uint: trust {seat_count()}
```

*Listing 2.6e. Declare what an external function promises*

Save this as `seats.qq`. Run `qq verify --json seats.qq`. The postcondition `ens ret<=40` promises at most 40 seats. It appears as `assumed`. The verifier has the declaration. It can't check the foreign implementation.

Run `qq safety --json seats.qq`. You'll find `seat_count` in `reachable_externs` and see `"ok":true` alongside `"assumed":1`. Run `qq safety --require-proved seats.qq`. It rejects this example.

When you read a safety report, keep the four outcomes separate.

- `proved` counts conditions the verifier established, such as the index bound in Listing 2.6a.
- `disproved` counts conditions it found to be false. These make the check fail.
- `unresolved_obligations` counts conditions it couldn't decide. The corresponding count in `qq verify --json` is called `unknown`. Try `qq verify --json checked.qq` with the tests included. The three assertions appear as `unknown` even though you saw them pass.
- `assumed` counts promises the verifier accepts, including preconditions and postconditions on external functions. Check those against the library you actually link.

## Rules

- Keep lengths with their data. Prefer checked indexing when you already have a view.
- For each `trust` block, write down what the primitive needs and find the code that guarantees it.
- Read the verification results alongside the reachable code. If checking failed, a `null` count means the analysis didn't run.
- Review the source behind each new dependency permission. Grant only what the application needs.

## Summary

You started with a single read. Keeping the length gave the compiler a bounds check it could prove. Taking a raw pointer left that proof to you. You can now follow the same decision through a library call and a package update.

In Part III you'll follow a program through the compiler, from source to the code that runs on your machine.
