# Trust and auditing

Your ferry ticket has a two-byte seat code. In `1A`, the second byte tells the printer which letter to print. If the reader stops after `1`, how do you keep the printer from reading past the end?

## Keep the length with the bytes

A `str` gives you the bytes and their length together. Let's use both. We want `letter` to give us the second byte if the code is two bytes long and `none` otherwise.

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

Start in an empty directory and save Listing 2.6a as `checked.qq`. Run `qq test checked.qq`. The test passes. We've tried three seat codes. How do we know the read is in bounds for all the others?

1. If the length is anything other than two, we return `none`. That takes care of `"1"` and `"10A"`.
2. To reach `code[1]`, we must have exactly two bytes. Their indices are 0 and 1. It's safe to read the second byte.

Let's ask the verifier to follow the same reasoning.

```sh
qq verify --no-tests --json checked.qq
```

A condition the verifier tries to establish is called an *obligation*. Look in the `obligations` array. There's just one entry.

```json
{"fn":"letter","file":"checked.qq","line":3,"kind":"bounds","status":"proved"}
```

Read the entry from left to right. In `letter`, on line 3 of `checked.qq`, the verifier proved the index was in bounds. Why did we pass `--no-tests`? It leaves test bodies out of the analysis. Try `qq verify --json checked.qq` too. You'll find three more entries, one for each assertion. All three say `unknown`. You saw the assertions pass when `qq test` ran them. Here `qq verify` is trying to prove them without running the program.

What have we proved about the letter itself? Add `assert(letter("19")=='9')` at the end of the test and run it again. It passes. If the printer only accepts letters from A to F, you'll need another check. Take the extra assertion out before we compare reports later.

Run `qq safety --json checked.qq` to find the assertions in the safety report. The report says `ok` is `true` and `root_unresolved_obligations` is 3. The check succeeded, and three conditions still need review. If the report includes `root_unresolved_locations`, here's the first entry in that array.

```json
{"file":"checked.qq","line":6,"column":9,"kind":"assert","span":null}
```

Go to line 6, column 9. That's the start of `letter("1A")=='A'`, the condition in the first assertion. Use the line and column when `span` is `null`. The v0.8.21 SDK omits this array. To find the three lines on that edition, look for the `unknown` entries in `qq verify --json checked.qq`.

## What changes when you take a pointer?

Suppose you're reviewing a low-level helper that takes a pointer to the first byte. A `const *byte` lets you read `*p`. How many more bytes can you read? The pointer type doesn't say. Save Listing 2.6b as `main.qq` and run `qq check main.qq`.

```qq expect-error: E105
_second(p const *byte) byte uses mem: p[1]

letter(code str) ?byte:
 if code.len!=2: return none
 _second(code.ptr)
```

*Listing 2.6b. Pass the pointer to a raw read*

```text
main.qq:3:1: error[E105]: function 'letter' performs undeclared effect(s): mem
main.qq:5:10: note: accessing raw '.ptr' requires mem
```

Notice that the length check is still there. What changed? Follow the note to line 5. Taking the raw pointer with `code.ptr` needs the `mem` effect. Calling `_second` needs it too. Look at line 1 to see where `_second` declares `uses mem` for its indexed read. Now look at line 3. There's no such declaration on `letter`. The compiler won't add it for you with `--fix`.

Adding `uses mem` to `letter` would pass that responsibility on to its callers. For the ticket printer, keep Listing 2.6a. When you do need a raw primitive, keep it private and make the wrapper check everything the primitive needs.

```qq check
_second(p const *byte) byte uses mem: p[1]

letter(code str) ?byte:
 if code.len!=2: return none
 trust {_second(code.ptr)}
```

*Listing 2.6c. Keep the raw read behind one length check*

Save this version as `wrapped.qq` and run `qq check wrapped.qq`. It passes. When you write `trust`, you take responsibility for the raw operations inside the block. Let's check that we can keep that promise.

1. What does `_second` need? To read `p[1]`, it needs at least two readable bytes starting at `p`.
2. What does `letter` supply? The early return leaves exactly two bytes. `code.ptr` points at the first, and the bytes stay available throughout the call.
3. Does anything still need the pointer afterwards? `_second` copies out a byte. It neither saves the pointer nor returns it.

Now imagine someone changes the helper to read a third byte. Which step breaks? The check in `letter` would still leave you with just two bytes.

`trust` masks the `mem` effect at that boundary. Other effects such as `alloc` and `io` still count. Run `qq sigs wrapped.qq`. You'll see `[trust]` beside the public `letter` function.

## Find the work left to review

Run both reports on the wrapper.

```sh
qq safety --json wrapped.qq
qq verify --no-tests --json wrapped.qq
```

The safety report shows one block in `unsafe_blocks` and one explicit declaration in `uses_mem`. Look at `reachable_trust_sites`. It lists two functions. Start with `letter`, where the check lives, then follow the call to `_second`, where the pointer is indexed.

Compare the two versions of `letter`. What happened to the obligation we saw on line 3 of `checked.qq`?

| Read | What the verifier sees | Bounds obligations |
| --- | --- | --- |
| `code[1]` in Listing 2.6a | A view with a known length on this path | One proved |
| `p[1]` in Listing 2.6c | A raw pointer with no length | None |

Before you run these two commands, predict which one will reject the wrapper.

```sh
qq safety --require-proved wrapped.qq
qq safety --max-trust 0 wrapped.qq
```

The first succeeds. Look for `proved=0 disproved=0 unknown=0` and `assumed=0` in its report. The flag rejects unknown or assumed obligations. Here there's no bounds obligation to reject. You still have to check the raw read yourself.

The second command counts the block itself. It exits with status 1 and ends with this line.

```text
qq safety: policy --max-trust failed
```

The limit also applies to loaded dependencies and standard library modules. Let's see what that means for a program with no `trust` block of its own.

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

Save this as `buffer.qq`. Run `qq run buffer.qq` to print `1A`, then `qq safety --json buffer.qq`. The `root_unsafe_blocks` count is zero. The requested file contains no `trust` blocks. The total `unsafe_blocks` includes the modules it imports, even code this program doesn't call.

Find `str.Buf.push_byte` in `reachable_trust_sites`. If the buffer is full, it reserves space first. It writes one byte through the raw pointer and only then increases the length. You'll also see `str.Buf.close` because `use` arranges cleanup. Your program can use both operations without taking a raw pointer itself.

## Check a dependency before granting access

You can try a dependency change with two local projects. From the directory containing `checked.qq`, create both projects.

```sh
qq init --lib tickets
qq init ferry
```

Replace `tickets/src/lib.qq` with Listing 2.6a. Change into `ferry` and run `qq add ../tickets`. This records the dependency in `qq.toml` and pins its current contents in `qq.lock`. Stay in `ferry` for the rest of the exercise.

Replace `src/main.qq` with two lines. Put `import tickets/lib` on the first line and `main(): assert(lib.letter("1A")=='A')` on the second.

From `ferry`, check that the application can call `letter`.

```sh
qq check src/main.qq
```

The check passes. You can also ask which permissions the package needs. Try `qq help pkg-audit`.

- The published v0.8.21 SDK prints `qq help: unknown command 'pkg-audit'`. Skip the `pkg-audit` commands below. You can follow the exercise with `qq check` and `qq pkg-verify`.
- If your compiler lists the command, run `qq pkg-audit` now. You'll see `No package capabilities required.`

### Change the implementation

Now replace `../tickets/src/lib.qq` with Listing 2.6c. The app sees the edit immediately because this is a local path dependency. Run `qq check src/main.qq` again. This time `E105` points to `_second` on line 1 of `lib.qq`. The message says `dependency 'tickets' uses disallowed capability 'mem'`.

Would granting `mem` be enough? Look at line 5. The wrapper uses `trust` there. Here's how `qq pkg-audit` shows both missing permissions at once.

```text
tickets mem (missing grant)
  src/lib.qq:1  lib._second
  src/lib.qq:5  lib.letter
tickets trust (missing grant)
  src/lib.qq:5  lib.letter
```

Why does `lib.letter` appear twice? Both entries point to line 5. The `trust` entry marks the promise we made in the wrapper. The `mem` entry marks the memory operations inside it. The public signature still accepts a `str` and returns a `?byte` without asking callers for `mem`. The application has to approve both capabilities for the package.

`qq pkg-audit` starts at the project's entry point and follows calls into dependencies. It succeeds even when it lists missing grants. The text report shows which permissions you've granted. In `qq pkg-audit --json`, each `package` and `capability` comes with a `required_by` list of functions, files and line numbers.

Now run `qq pkg-verify`. It exits with status 1 and prints this message.

```text
err drift:tickets
```

The lock still describes Listing 2.6a. Granting permission to use memory won't update that record. Let's try the two steps separately.

### Review the change and update the lock

Only the application can grant permission. Let's start by granting just the capability named in the first error. Add this table to `qq.toml` in the current directory.

```toml
[allow-unsafe]
tickets = ["mem"]
```

Run `qq check src/main.qq`. You'll get `E105` again. This time it points to `letter` on line 5 and names the missing `trust` permission.

Change the line to `tickets = ["trust", "mem"]`. Now `qq check src/main.qq` passes. Try `qq pkg-verify` again. You'll still get `err drift:tickets`. Once you've reviewed the change, update the local pin and check the result.

```sh
qq add ../tickets
qq pkg-verify
qq check src/main.qq
qq safety --json src/main.qq
```

This time `qq pkg-verify` prints `ok 1`. The application still has zero `root_unsafe_blocks`. The dependency contributes one `trust` block. If you run `qq pkg-audit`, both capabilities now say `granted`.

Each dependency name needs its own grant, including indirect dependencies. Leave out a name to deny all four capabilities. The other two are `mmio` for memory-mapped I/O and `extern` for foreign declarations and link settings such as C sources and libraries.

Review the whole package before granting access. A source file that the application never imports can still cause `qq check` and `qq add` to fail, even when `qq pkg-audit` lists no reachable uses.

For this printer you can remove both permissions. Restore Listing 2.6a in `../tickets/src/lib.qq`, remove the `[allow-unsafe]` table and repeat the four commands above. Check `qq.toml` and `qq.lock` together. The total `unsafe_blocks` is back to zero.

## Read an assumption

Go back to the directory containing `checked.qq`. What if the number of seats comes from a library written in another language? You can check its declaration without linking or running the library.

```qq check
extern seat_count() uint uses mem ens ret<=40

count() uint: trust {seat_count()}
```

*Listing 2.6e. Declare what an external function promises*

Save this as `seats.qq`. Run `qq verify --json seats.qq`. The postcondition `ens ret<=40` promises at most 40 seats. It appears as `assumed`. The verifier has the declaration. It can't check the foreign implementation.

Run `qq safety --json seats.qq`. You'll find `seat_count` in `reachable_externs` and see `"ok":true` alongside `"assumed":1`. Remember how `--require-proved` accepted the raw read with no obligations? Try `qq safety --require-proved seats.qq`. This time there's an assumption to reject. The command exits with status 1 and ends with this line.

```text
qq safety: policy --require-proved failed
```

When you read a safety report, keep the four outcomes separate.

- `proved` counts conditions the verifier established, such as the index bound in Listing 2.6a.
- `disproved` counts conditions it found to be false. A disproved condition makes `qq verify` and `qq safety` exit with status 1.
- `unresolved_obligations` counts conditions it couldn't decide. The corresponding count in `qq verify --json` is called `unknown`.
- `assumed` counts promises the verifier accepts, including preconditions and postconditions on external functions. Check those against the library you actually link.

Try a condition you can check by hand. Save `seat_limit() uint ens ret<=40: 41` as `limit.qq` and run `qq verify --json limit.qq`. You get one disproved obligation. Change `41` to `40` and run the command again. The postcondition is now `proved`.

## Rules

- Keep lengths with their data. Prefer checked indexing when you already have a view.
- For each `trust` block, write down what the primitive needs and find the code that guarantees it.
- Read the verification results alongside the reachable code. If checking failed, a `null` count means the analysis didn't run.
- Review the source behind each new dependency permission. Grant only what the application needs.

## Summary

We started with a single byte. Keeping the length with the bytes let qq prove the read was in bounds. Taking a raw pointer left that proof to you. You can now follow that choice through a library call and a package update.

In Part III you'll [follow a program through the compiler](compiler-pipeline.md), from source to the code that runs on your machine.
