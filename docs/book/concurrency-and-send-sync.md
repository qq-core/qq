# Concurrency, Send and Sync

There's one seat left on the ferry. The two ticket desks can both see it. What stops them selling it twice?

We'll start with a smaller job. Give a worker a passenger's name and ask it to count the bytes. As you work through the examples, keep asking who else can still reach the data.

Run the worker examples on a target with OS threads, such as x86-64 Linux.

## Move a job to a worker

A call to `par.go` starts a worker with one argument. If it starts successfully, you get a **future**, a handle you can use to wait for the result. Calling `join()` waits for the worker to finish and gives you that result.

Let's send the worker a view of Cocoa's name. Notice that the very next line calls `join()`. Will that be enough to let the worker borrow our buffer?

```qq expect-error: E134
import std/par
import std/str

struct Ticket: name str
struct Job: ticket Ticket

byte_count(job Job) uint: job.ticket.name.len

main()!thread uses alloc sync io:
 name=str.buf_from("Cocoa")
 job=Job{Ticket{name.as_str()}}
 result=par.go(byte_count,job)?
 print_u(result.join())
```

*Listing 2.5a. Sending a ticket with a borrowed name*

```text
main.qq:12:9: error[E134]: 'par.go' requires a Send type argument, got 'Job'. Field 'ticket.name' has type 'str'.
```

The answer is in the field path at the end of the message. Look up `ticket` in `Job`, then `name` in `Ticket`. We gave the worker a `str`. The view knows where the bytes are, but the buffer in `main` still owns them.

`Send` answers the question “Can this value move to another thread?” The check happens at `par.go`. Joining immediately doesn't change the type of the argument. Let's give the worker the buffer itself.

```qq run
import std/par
import std/str

struct Ticket: name str.Buf
struct Job: ticket Ticket

byte_count(job Job) uint uses alloc: job.ticket.name.len

main()!thread uses alloc sync io:
 name=str.buf_from("Cocoa")
 job=Job{Ticket{name}}
 result=par.go(byte_count,job)?
 print_u(result.join())
```

*Listing 2.5b. Sending the buffer itself*

This prints `5`. Let's follow the buffer through the call.

1. `Job{Ticket{name}}` moves the buffer into the ticket, then the ticket into `job`.
2. `par.go` takes `job`. If the thread fails to start, `par.go` drops the job and returns `!thread`. Either way, `main` has given up the buffer.
3. On success, `byte_count` reads the length and closes the buffer on return. That's why it now declares `uses alloc`.

Remember [who closes the buffer](effects-and-capabilities.md#who-closes-the-buffer)? Remove `uses alloc` from `byte_count` alone and run `qq check main.qq`. The `E105` note points to `job` on line 7 and says `implicit cleanup of 'Job' requires alloc`. Follow the fields down to the buffer, just as you did for the borrowed name. Put `uses alloc` back before you run the program.

Try replacing `"Cocoa"` with `"Zoë"`. How many bytes will the worker count? You get `4`. The last letter takes two bytes in UTF-8.

The result crosses the same boundary in the other direction. Here it's a `uint`, so the caller gets a `par.Future<uint>`. Both argument and result must be `Send`. Join once to collect the result. If you let the future go out of scope without joining, its cleanup waits for the worker and drops the result.

The check follows record fields, enum payloads, tuples, optionals and array elements. Making the ticket in Listing 2.5a optional would still leave a borrowed name inside `?Ticket`. Some values have to stay on their original thread for other reasons. A handle with an `os.ThreadBound` field fails the same check even if it has no borrowed data.

### Follow a field path through a vector

What if we send a batch of tickets? Start with the borrowed name in Listing 2.5a and make three changes.

1. Give `Job` a field `tickets Vec<Ticket>` in place of `ticket Ticket`.
2. Change the worker to `byte_count(job Job) uint uses alloc: job.tickets[0].name.len`. The worker will have a vector to close.
3. Put one ticket in the vector with `job=Job{[Ticket{name.as_str()}]}`.

Run `qq check main.qq`. You'll get `E134` at `par.go` again. In the v0.8.21 release the message ends with `Field 'tickets' has type 'Vec<Ticket>'.` If you build qq from the current source, you'll see `Field 'tickets[].name' has type 'str'.`

Read `[]` as “look inside one element”. Even if the message stops at `tickets`, you can follow the path yourself. The vector owns its tickets. Does each ticket own its name?

Each ticket still borrows its name. Apply the fix from Listing 2.5b. Change the field to `name str.Buf` and put `Ticket{name}` in the vector. Now `qq check main.qq` succeeds and `qq run main.qq` prints `5`.

### Try the worker on WebAssembly

Save Listing 2.5b as `main.qq` again and run `qq check main.qq`. The check succeeds. Now try `qq run -t wasm32 main.qq`. At run time, `par.go` returns the `thread` error and `?` passes it out of `main`. You'll see `qq error: thread`.

The [WASI target](backends-and-targets.md#give-webassembly-a-host) also has no thread support. Build the same listing with `qq build -t wasm32-wasi -o app.wasm main.qq`. The build stops with `wasm32-wasi: unsupported builtin thread_join`. Both v0.8.21 and the source build give these results.

## Keep a handle in each thread

Now suppose you want to print the name in `main` whilst the worker counts its bytes. You can keep a single buffer and give each thread a handle to it.

```qq run
import std/par
import std/str

byte_count(name par.Shared<str.Buf>) uint uses alloc sync: name.as_ref().len

main()!thread uses alloc sync io:
 name=par.shared(str.buf_from("Cocoa"))
 result=par.go(byte_count,name.clone())?
 puts(name.as_ref().as_str())
 print_u(result.join())
```

*Listing 2.5c. Reading the same name in two threads*

You'll see `Cocoa` and then `5`. The worker may finish first. Only `main` prints, so the order of the two lines is fixed.

`par.shared` takes the buffer. Cloning the `par.Shared<str.Buf>` handle increments a reference count. Both handles refer to the same bytes. Each thread borrows through its own handle with `as_ref()`, which returns a `const *T`. When the last handle closes, the buffer closes too.

Can we do this with any value we can send to a worker? Sharing means more than one thread can reach the same value at the same time. `Sync` asks whether that shared access is safe for the type.

The value inside a `par.Shared<T>` must pass this check. Let's try a `cell.Cell<uint>`, a small container that lets us change a number through a shared pointer.

```qq expect-error: E134
import std/cell
import std/par

struct Desk: left cell.Cell<uint>

main() uses alloc sync io:
 desk=Desk{cell.new<uint>(1)}
 shared=par.shared(desk)
 print_u(shared.as_ref().left.get())
```

*Listing 2.5d. Trying to share a single-threaded cell*

```text
main.qq:8:9: error[E134]: 'Cell<uint>' in field 'left' does not support shared reads (requires Sync) (use par.shared_lock and read via .with)
```

We only called `get()`. Why is a read a problem? If two threads each had a handle, one of them could write to the cell whilst the other was reading it. The cell has no lock. qq checks the type when you construct the shared handle.

The message suggests putting the cell behind a lock. We'll try a lock in a moment. First, suppose only one desk needs the count. Let's give that worker the whole cell.

```qq run
import std/cell
import std/par

struct Desk: left cell.Cell<uint>

remaining(desk Desk) uint: desk.left.get()

main()!thread uses alloc sync io:
 desk=Desk{cell.new<uint>(1)}
 result=par.go(remaining,desk)?
 print_u(result.join())
```

*Listing 2.5e. Giving one worker the desk*

The worker returns `1`. There's no second handle to the desk. Moving it works because `cell.Cell<uint>` is `Send`. Sharing it failed because it isn't `Sync`.

## Sell the last seat

You might put the seat count in a mutable global so both desks can see it. Let's try that with just one worker.

```qq expect-error: E134
import std/par

mut left uint=1

reserve(n uint) bool uses state:
 if left<n: return false
 left-=n
 true

main()!thread uses alloc sync state io:
 result=par.go(reserve,1)?
 if result.join(): puts("sold")
 print_u(left)
```

*Listing 2.5f. Reaching a global from a worker*

```text
main.qq:11:9: error[E134]: 'par.go' worker cannot access mutable global state ('uses state') across threads
```

The argument and result are both `Send`. This time, look at `reserve` itself. Its `uses state` declares access to a mutable global.

Remove `state` from `main` alone and check the program again. Now you get `E105` as well as `E134`. Put `state` back and only `E134` remains. Declaring the effect tells qq about the access. It doesn't arrange for one desk to wait for the other.

Put the number of seats in a `par.SharedLock<uint>` and give each desk a handle. Have each desk hold the lock from the moment it checks availability until it updates the count.

```qq run
import std/par

reserve(left const *par.SharedLock<uint>) bool uses sync:
 guard=left.lock()
 seats=guard.as_mut()
 if *seats==0: return false
 *seats-=1
 true

sell(left par.SharedLock<uint>) uses alloc sync io:
 if reserve(&left): puts("sold")

main()!thread uses alloc sync io:
 left=par.shared_lock<uint>(1)
 group=par.scope()
 group.go(sell,left.clone())?
 group.go(sell,left.clone())?
 group.wait()
 print_u(left.get())
```

*Listing 2.5g. Two desks, one seat*

You should see `sold` once, followed by `0`. Start in `main` and follow the three handles.

1. `par.shared_lock<uint>(1)` puts the count behind a lock. We keep the first handle in `left`.
2. `par.scope()` creates a `par.Scope`, a group of workers we'll wait for together. Each `group.go` starts a worker that returns no value. Each call to `left.clone()` gives one desk a handle to the same count.
3. `group.wait()` waits for both desks to finish. Only then does `main` read the count through its own handle.

Now look inside `reserve`. Either desk can acquire the lock first. Let's follow a sale where desk A gets the lock and desk B has to wait.

```svg diagram
<svg viewBox="0 0 380 232">
  <title>Desk A holds the lock while it sells the last seat. Desk B acquires the lock afterwards and finds no seats left.</title>
  <text class="label" x="90" y="23" text-anchor="middle">Desk A</text>
  <text class="label" x="290" y="23" text-anchor="middle">Desk B</text>
  <rect class="node" x="8" y="37" width="164" height="86" rx="8"/>
  <text class="label" x="90" y="61" text-anchor="middle">Lock acquired</text>
  <text class="note" x="90" y="85" text-anchor="middle">Takes the last seat</text>
  <text class="label" x="90" y="109" text-anchor="middle">Guard closes</text>
  <text class="note" x="290" y="74" text-anchor="middle">Waits at lock()</text>
  <path class="edge" d="M 178,104 H 290 V 127 M 284,120 L 290,127 L 296,120"/>
  <text class="note" x="90" y="180" text-anchor="middle">Prints “sold”</text>
  <rect class="accent" x="208" y="136" width="164" height="86" rx="8"/>
  <text class="label" x="290" y="160" text-anchor="middle">Lock acquired</text>
  <text class="note" x="290" y="184" text-anchor="middle">0 seats left</text>
  <text class="label" x="290" y="208" text-anchor="middle">Guard closes</text>
</svg>
```

Notice the `const` in `reserve`. You can take the lock through a read-only pointer to the handle. `left.lock()` returns a `par.LockGuard<uint>`. Calling `as_mut()` on the guard gives you a `*uint` for the count. Returning from `reserve` closes the guard and unlocks the count, including on the early `return false`. The winning desk can now print without making the other desk wait for the printer.

The protected value must be `Send`. A lock lets you share a `Send` value that lacks `Sync`, such as the desk in Listing 2.5e. Putting a borrowed `str` behind a lock would still fail. A lock can't keep the bytes alive.

A data race occurs when different threads access the same memory without synchronisation and at least one writes. The lock prevents that here. There's still a way to get the booking wrong. Imagine calling `left.get()` and later `left.set(0)`. Each call takes the lock separately. Both desks could read `1` before either writes `0`. To sell just one ticket you need the check and the update under the same guard.

Try Listing 2.5g with two seats. Set `left=par.shared_lock<uint>(2)`. Can the second desk sell its seat before the first desk prints `sold`?

Yes. The guard closes when `reserve` returns. The desks still take turns selling seats, but they can print at the same time. On x86-64 Linux, run `qq run -t x86_64-linux main.qq` a few times. You might see `soldsold` on one line followed by a blank line. Both calls to `puts` can write the word before either writes its newline.

Why does `0` still come last? `group.wait()` waits for both workers to finish printing. If you need one line per sale, [give one worker the job of printing](#pass-tickets-down-a-channel).

What if the first worker starts and the second fails to start? The `?` would return early, before `group.wait()`. Closing the scope joins any workers still running. A scope still requires `Send` arguments.

## Keep a copy after unlocking

What if you need to print the seat count outside the lock? Let's try saving a pointer.

```qq expect-error: E130
import std/par

main() uses alloc sync io:
 left=par.shared_lock<uint>(1)
 guard=left.lock()
 seats=guard.as_mut()
 guard.close()
 print_u(*seats)
```

*Listing 2.5h. Reading through a pointer after releasing the lock*

```text
main.qq:8:11: error[E130]: use of 'seats' invalidated by mutation of 'guard' (finish using the view before writing through or closing the guard)
main.qq:7:2: note: borrow invalidated here
main.qq:6:2: note: view declared here
```

The count is still there. What's gone is your exclusive access to it. As soon as `guard.close()` runs, another desk could change the count. Copy the number whilst you have the lock.

```qq run
import std/par

main() uses alloc sync io:
 left=par.shared_lock<uint>(1)
 guard=left.lock()
 seats=guard.as_mut()
 remaining=*seats
 guard.close()
 print_u(remaining)
```

*Listing 2.5i. Taking a snapshot under the guard*

This prints `1`. The last read through `seats` is now on line 7, before the guard closes. Line 9 prints the copy in `remaining`. It tells you how many seats were available when you looked. Use `reserve` to make a sale.

## Pass tickets down a channel

One thread can print tickets for both desks. Use a bounded queue, `sync.Chan<T>`, to hand the printer each name in turn. We'll start with a single sender so you can predict the order.

```qq run
import std/par
import std/str
import std/sync

print_tickets(inbox par.Shared<sync.Chan<str.Buf>>) uses alloc sync io:
 q=inbox.as_ref()
 while name=q.recv():
  puts(name.as_str())

main()!thread uses alloc sync io:
 inbox=par.shared(sync.chan<str.Buf>(2))
 group=par.scope()
 group.go(print_tickets,inbox.clone())?
 q=inbox.as_ref()
 assert(q.send(str.buf_from("Cocoa")))
 assert(q.send(str.buf_from("Pip")))
 q.shutdown()
 group.wait()
```

*Listing 2.5j. Sending two names and stopping the printer*

This prints `Cocoa` and then `Pip`. Notice the two kinds of ownership in the program. The sender and printer share the channel through `par.Shared`. Each message travels from one owner to the next.

1. A successful `send` moves a buffer into the channel. The message must be `Send`.
2. `recv()` takes the oldest queued buffer. The `while` binds that buffer to `name`.
3. `puts` borrows the text. At the end of this iteration `name` closes, and the printer asks for another ticket.

Why does `main` need `io` when only `print_tickets` calls `puts`? Remove `io` from `main` alone and run `qq check main.qq`. The `E105` error points to `main` on line 10. The note points to `print_tickets` on line 13, where you pass the worker to `group.go`. As in [Listing 1.5a](effects-and-capabilities.md#follow-an-effect-through-a-call), the caller needs the effect too. Put `io` back and the check passes.

The channel handles synchronisation internally.

Whilst the channel is open, `send` waits for space if it's full and `recv` waits for a message if it's empty. `shutdown()` stops new sends and lets the printer drain the queue. Once the queue is empty, `recv()` returns `none` and the loop ends. Closing the channel drops any unread owners.

Why shut down before calling `wait()`? Reverse those two lines on paper. The printer waits for another name and the sender waits for the printer to finish. That's a deadlock. All the ownership checks still pass.

## What happens to a rejected message?

`try_send` lets you avoid waiting for space. It returns `false` if the channel is full or shut down. Suppose you want to print a name at the desk if the send fails. Let's shut down the channel first so the send must fail.

```qq expect-error: E123
import std/par
import std/str
import std/sync

main() uses alloc sync io:
 inbox=sync.chan<par.Shared<str.Buf>>(1)
 inbox.shutdown()
 name=par.shared(str.buf_from("Cocoa"))
 if !inbox.try_send(name):
  puts(name.as_ref().as_str())
```

*Listing 2.5k. Try to read the name after a failed send*

```text
main.qq:10:8: error[E123]: use of moved owning value 'name'
```

Read line 9 first. `try_send` takes the handle by value and closes it before returning `false`. The error on line 10 catches the attempt to read through the handle after it has moved.

Send a clone so the desk keeps its own handle.

```qq run
import std/par
import std/str
import std/sync

main() uses alloc sync io:
 inbox=sync.chan<par.Shared<str.Buf>>(1)
 inbox.shutdown()
 name=par.shared(str.buf_from("Cocoa"))
 if !inbox.try_send(name.clone()):
  puts(name.as_ref().as_str())
```

*Listing 2.5l. Keep a handle for the fallback*

This prints `Cocoa`. The failed send closes the clone. Your original handle keeps the buffer alive.

Both `send` and `try_send` consume an owning argument even when they return `false`. You can see the handles come and go by counting them.

```qq test
import std/par
import std/str
import std/sync

test "a full channel drops the rejected handle":
 q=sync.chan<par.Shared<str.Buf>>(1)
 name=par.shared(str.buf_from("Cocoa"))
 assert(q.try_send(name.clone()))
 assert(!q.try_send(name.clone()))
 assert(name.strong_count()==2)
 q.shutdown()
 assert(!q.send(name.clone()))
 assert(name.strong_count()==2)
 first=q.recv() else trap()
 assert(first.as_ref().as_str()=="Cocoa")
 first.close()
 assert(name.strong_count()==1)
```

*Listing 2.5m. Counting handles on a full channel*

The first clone fills the only slot. At that point there are two handles, yours and the queued one. The second clone is dropped before `try_send` returns. The same happens to the clone sent after shutdown. Receiving the queued handle and closing it leaves you with just the original.

## What does the closure capture?

Three passengers have boarded. You want a worker to print that count whilst you scan the next ticket. The scanner has to stay on the thread that runs the desk.

In Listing 2.5j we passed a function and a channel handle to `group.go`. This time let's pass a closure to `group.spawn`. There's nothing between the bars in `move ||`, so the worker calls the closure without arguments. Remember how the closure in [Listing 1.6d](closures-and-modules.md#keep-a-rule-after-the-call) kept a copy of `limit`? What will this one keep?

```qq expect-error: E134
import std/os
import std/par

struct Scanner:
 _thread os.ThreadBound
 boarded uint

main()!thread uses alloc sync io:
 scanner=Scanner{boarded=3}
 group=par.scope()
 group.spawn(move || { print_u(scanner.boarded) })?
 scanner.boarded++
 group.wait()
 print_u(scanner.boarded)
```

*Listing 2.5n. Reading the count inside the closure*

```text
main.qq:11:2: error[E134]: 'par.spawn' requires a Send closure, capture 'scanner' has type 'Scanner'
```

The message says `par.spawn` and points to our call to `group.spawn` on line 11. Notice the name after `capture`. We only read one field, but the closure captures the whole `scanner`. Its `os.ThreadBound` field means that `Scanner` isn't `Send`.

In [Listing 2.4l](diagnostics-walkthrough.md#e134-what-crosses-the-thread-boundary) we read `desk.tickets` at the desk and passed the number to `par.go`. Here we can read `scanner.boarded` at the desk too. Let's do that before we create the closure.

```qq run
import std/os
import std/par

struct Scanner:
 _thread os.ThreadBound
 boarded uint

main()!thread uses alloc sync io:
 scanner=Scanner{boarded=3}
 count=scanner.boarded
 group=par.scope()
 group.spawn(move || { print_u(count) })?
 scanner.boarded++
 group.wait()
 print_u(scanner.boarded)
```

*Listing 2.5o. Copying the count before creating the closure*

You'll see `3` and then `4`. Two lines explain why.

1. `count=scanner.boarded` copies the number. The closure captures that `uint`. Even if the next passenger boards before the worker starts printing, the worker still has `3`.
2. `group.wait()` waits for the worker to finish printing. Only then does the desk print the new count.

Try moving `scanner.boarded++` just above `group.spawn`. What will the worker print? Now move it above `count=scanner.boarded`. The first change still gives you `3` then `4`. The second gives you `4` twice.

## Rules

- Check the argument and the result for `Send`. If `E134` gives a field path, follow it to the type that failed.
- Check what a worker closure captures. If it only needs a number from a thread-bound handle, copy the number first.
- A public caller declares the worker's effects too. If `E134` mentions `state`, look for access to a mutable global in the worker or its cleanup.
- Use `Shared<T>` for shared reads of a `Sync` value. Clone a handle before handing it to another worker.
- Keep a check and its update under one `SharedLock<T>` guard. Copy out any numbers you need afterwards.
- Treat an owner as moved once you send it, even if the send fails.
- Give each waiting worker a way to finish before you join it.

## Summary

You kept the check and the sale under one guard, so only one desk could sell the last seat. We've relied on the library to make that guard safe to use. In [Trust and auditing](trust-and-auditing.md), we'll look inside a small library and work out which promises we need to check ourselves.
