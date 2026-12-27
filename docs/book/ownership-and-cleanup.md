# Ownership and cleanup

Cocoa has booked seat 1A on the ferry. You've got her name in a buffer. You'd like to add the seat number, print the ticket and free the buffer. Who frees it if you pass it on to the printer?

In qq, an **owner** is responsible for cleaning up a value. You can pass that responsibility on. Let's follow it through a small program.

## Move a buffer

```qq run playground
import std/str

main() uses alloc io:
 pending=str.buf_from("Cocoa")
 name_len=pending.len
 ready=pending
 ready.push(" in 1A")
 puts(ready)
 print_u(name_len)
```

*Listing 2.1a. Add a seat number to the passenger's name*

You'll see `Cocoa in 1A` and then `5`. Two assignments in this program look much the same. They do different things.

- `name_len=pending.len` copies a number. It keeps the original byte count even after you add the seat.
- `ready=pending` moves a `str.Buf`. The allocation now belongs to `ready`. The move itself copies no text.
- `puts(ready)` borrows the text for the call. When `main` ends, qq calls `ready.close()` to free the buffer.

```svg diagram
<svg viewBox="0 0 440 154">
  <title>Moving pending to ready passes on the duty to close one buffer</title>
  <text class="note" x="12" y="24">Before the move</text>
  <text class="note" x="286" y="24">After the move</text>
  <rect class="node" x="12" y="36" width="140" height="48" rx="7"/>
  <text class="label" x="82" y="66" text-anchor="middle">pending</text>
  <path class="edge" d="M 160 60 H 278 M 270 53 L 278 60 L 270 67"/>
  <rect class="accent" x="286" y="36" width="142" height="48" rx="7"/>
  <text class="label" x="357" y="66" text-anchor="middle">ready</text>
  <path class="edge" d="M 82 84 V 104 H 357 V 84 M 220 104 V 117"/>
  <text class="note" x="220" y="139" text-anchor="middle">One buffer, one owner at a time</text>
</svg>
```

Now ask both names to print the ticket.

```qq expect-error: E123
import std/str

main() uses alloc io:
 pending=str.buf_from("Cocoa")
 ready=pending
 puts(pending)
 puts(ready)
```

*Listing 2.1b. Try to use the old owner*

Run `qq check main.qq`. You'll get `E123`, `use of moved owning value 'pending'`. The mistake is on the first `puts`. By then, `ready` has already taken the buffer.

If you only need to print the name twice, call `puts(ready)` twice. If you want to keep the original name whilst you edit the ticket, make a copy of the text.

```qq run
import std/str

main() uses alloc io:
 pending=str.buf_from("Cocoa")
 ready=str.buf_from(pending)
 ready.push(" in 1A")
 puts(pending)
 puts(ready)
```

*Listing 2.1c. Keep two independent buffers*

`str.buf_from` reads the bytes in `pending` and allocates storage for the copy. You'll see `Cocoa` followed by `Cocoa in 1A`. Each buffer has its own cleanup.

## Choose what to copy

Some types offer a `.clone()` method. Check what it copies. Suppose you'd like to try a new booking without changing the passenger count for Friday.

```qq test
import std/map

test "keep the original passenger count":
 sold=map.str_new()
 sold.set("Friday",8)
 plan=sold.clone()
 plan.set("Friday",9)
 assert((sold.get("Friday")??0)==8)
 assert((plan.get("Friday")??0)==9)
```

*Listing 2.1d. Try a booking on a copy of the table*

Run this one with `qq test main.qq`. The two assertions check both counts after the edit. `StrMap.clone()` copies the table and the numbers. The keys still borrow their text. Here the key is a string literal, so it's available to both tables for the whole program. Later you'll see a shared handle whose `.clone()` keeps one payload alive for two callers.

## Decide where cleanup belongs

You can return an owner from a function. You can also write `use` to promise that a binding will stay in its scope and close there. Let's put that promise in the wrong place.

```qq expect-error: E123
import std/str

ticket(name str) str.Buf uses alloc:
 use text=str.buf_from(name)
 text.push(" in 1A")
 text

main() uses io alloc:
 use stub=ticket("Cocoa")
 puts(stub)
```

*Listing 2.1e. Try to return a managed buffer*

The final `text` is the return value. The compiler reports `E123`, `cannot move 'text' from a 'use' binding (bind without 'use' to transfer ownership)`. It also points back to the line that scheduled cleanup. Keep `use` at the receiving end.

```qq run
import std/str

ticket(name str) str.Buf uses alloc:
 text=str.buf_from(name)
 text.push(" in 1A")
 text

main() uses io alloc:
 use stub=ticket("Cocoa")
 puts(stub)
```

*Listing 2.1f. Return the owner and close it in the caller*

The last expression moves the buffer out of `ticket`. In `main`, `stub` owns it until the function ends. A plain local would also close automatically. Write `use` when you want qq to reject a later move or manual close of that binding.

Passing an owner **by value** works the same way as returning it. A parameter of type `str.Buf` takes responsibility for cleanup when the call starts. A `str` parameter borrows the bytes. If the function returns a view into them, the owner must still be available when you use that view.

## Watch cleanup happen

Let's make each cleanup visible. A hold on a seat prints its seat number when released. Before you run the next program, try to predict which number you'll see first.

```qq run playground
struct Hold: seat str

Hold.close() uses io: puts(seat)

reserve(cancel bool) uses io:
 outer=Hold{"1A"}
 use inner=Hold{"1B"}
 if cancel: return
 outer.close()
 puts("done")

main() uses io:
 reserve(true)
 reserve(false)
```

*Listing 2.1g. Return early or release a hold yourself*

The first call returns early. qq closes the two holds in reverse binding order, printing `1B` then `1A`. The second call closes `outer` by hand. You'll see `1A`, `done` and finally `1B`. There's no second close of `outer`.

Tying a resource to an owner this way is called **RAII** (Resource Acquisition Is Initialisation). It makes cleanup deterministic. Ordinary scope exits include falling off the end, `return`, propagating an error with `?`, `break` and `continue`. A trap or a process being killed is a different matter.

An infallible `close()` method with no arguments and no return value supplies the cleanup for the whole type. Without it, qq works through the owned parts of a value. Record fields and array elements close in reverse order. An optional closes its payload if present. Following a pointer or slice to close somebody else's storage would be wrong, so cleanup stops there.

If you add your own `close()` to a record with owning fields, you take over their cleanup too. The effects count even for automatic calls. That's why `reserve` declares `io` and the caller of `ticket` declares `alloc`.

## Schedule work with `defer`

Sometimes the work belongs to a particular block. You might want to print the final count on your way out of the ticket office.

```qq run
main() uses io:
 sold=1
 defer puts("desk closed")
 defer print_u(sold)
 sold=2
```

*Listing 2.1h. Report the final value of a counter*

A `defer` remembers which variable you meant when you wrote it. It reads the value when the block ends. The two statements run in reverse order, so you get `2` followed by `desk closed`. Save a separate copy of the number first if you need the count as it was when you registered the action.

## What if the next step fails?

Suppose Cocoa wants to swap seats. Keep the old hold whilst you ask for a new one.

```qq run
struct Hold: seat str

Hold.close() uses io: puts(seat)

vacant(ok bool) Hold!taken:
 ok else taken
 Hold{"1B"}

change(ok bool)!taken uses io:
 current=Hold{"1A"}
 current=vacant(ok)?
 puts("swapped")

main() uses io:
 change(false) !taken: puts("taken")
 change(true) !taken: return
```

*Listing 2.1i. Replace a hold with the result of a fallible call*

In the first call, `vacant(false)?` returns an error. The assignment never takes place. The old hold is still live, so leaving `change` prints `1A` before the handler prints `taken`. To keep the old seat after a failed swap, handle the error inside the scope that owns the hold.

On success, qq closes the old value just before storing the new one. You'll see `1A`, `swapped` and `1B`. Closing `current` before asking for a replacement would give up the seat even if the swap failed.

Now try booking two seats in one call. Each hold here is a **temporary**. Neither has a local name.

```qq run
struct Hold: seat str
Hold.close() uses io: puts(seat)

fare(paid bool) uint!unpaid:
 paid else unpaid
 12

book(a,b Hold,price uint) uses io: print_u(price)

reserve(paid bool)!unpaid uses io:
 book(Hold{"1A"},Hold{"1B"},fare(paid)?)

main() uses io:
 reserve(false) !unpaid: puts("cancelled")
 reserve(true) !unpaid: return
```

*Listing 2.1j. Fail whilst evaluating the last argument*

Read the call to `book` from left to right. Both holds exist by the time qq evaluates `fare(paid)?`.

- On failure, `book` never runs. The caller closes the completed temporaries in reverse order. You see `1B`, `1A`, then `cancelled`.
- On success, the call starts. The parameters `a` and `b` now own the holds. You see the price `12`, then `1B` and `1A` as `book` returns.

A named owner keeps its own scheduled cleanup until the call starts. The same distinction matters when you build a record and one of its later fields fails.

## Rules

- Move an owner when you're finished with it. Borrow it for a read. Make a copy when you need independent data.
- A live owner closes on scope exit. Moving it passes that duty on. Closing it early fulfils the duty.
- A `use` binding stays in one scope. A `defer` schedules a statement for the end of that scope.

## Summary

You can work out when the ticket buffer is freed by following its owner. There's no need for a garbage collector to search for unused buffers. The compiler also tracks who can still read the bytes, without asking you to write lifetime parameters. In [Borrowing and views](borrowing-and-views.md), you'll let the printer read just the passenger's name and then reuse the buffer.
