# Diagnostics walkthrough

You've got a compiler error in the ticket office. The highlighted line prints a name. Do you need to change the print call, the line that borrowed the name or the code that ran in between?

Let's break six small programs. For each one, save the first listing as `main.qq` and run `qq check main.qq`. Read the diagnostic before you look at the fix. Then replace the file with the working version and run `qq run main.qq`. The last example needs a target with threads.

## E114. Who can write?

We want to sell a seat. The function gets a pointer to the number of free seats.

```qq expect-error: E114
sell(left const *uint):
 if *left>0: *left-=1

main() uses io:
 free=3
 sell(&free)
 print_u(free)
```

*Listing 2.4a. Try to sell through a read-only pointer*

```text
main.qq:2:14: error[E114]: cannot mutate through 'const' pointer or immutable target
```

Let's take the first location apart. In `main.qq:2:14`, the `2` is the line and `14` is the column. Both start at one. Read the error at that spot. If there's a note, follow it back to the operation that led to the error.

Look at the two uses of `*left` on line 2. The first reads the number to see if it's positive. The second has to store a smaller number. In `left const *uint`, you've promised the caller that you won't write through this pointer.

The caller owns a writable number and wants `sell` to update it. Ask for that access in the parameter.

```qq run playground
sell(left *uint):
 if *left>0: *left-=1

main() uses io:
 free=3
 sell(&free)
 print_u(free)
```

*Listing 2.4b. Let the caller lend write access*

You'll see `2`. Notice that the call still says `sell(&free)`. What changed is the permission the function asks for. Try starting with `free=0`. Now `sell` can write, but does it? The condition fails and you see `0`.

## E122. What keeps the bytes alive?

This time the printer asks for a name. We build it in a buffer, take a view and save the view for the next statement.

```qq expect-error: E122
import std/str

main() uses io alloc:
 name=str.buf_from("Cocoa").as_str()
 puts(name)
```

*Listing 2.4c. Save a view into an unnamed buffer*

```text
main.qq:4:7: error[E122]: cannot keep a view of a temporary owner (bind the owner first)
```

Read line 4 from the inside out. `str.buf_from("Cocoa")` allocates a copy. The literal lasts for the program, but `.as_str()` borrows the copy. What owns that copy by the time `puts` runs? Only the view has a name.

Before you fix the error, run `qq check --warn-leaks main.qq`. You'll see a warning at the same spot.

```text
main.qq:4:7: warning[E131]: projecting from a temporary owner may leak, bind it for automatic cleanup
```

`E122` asks what keeps the bytes alive for `puts`. `E131` asks who will close the buffer. We can answer both questions by giving the buffer its own binding.

```qq run
import std/str

main() uses io alloc:
 ticket=str.buf_from("Cocoa")
 name=ticket.as_str()
 puts(name)
```

*Listing 2.4d. Keep the buffer beside the view*

Run `qq check --warn-leaks main.qq` again. Both diagnostics are gone. The program prints `Cocoa`. Now the buffer lives through the call and closes at the end of `main`. If all you need is the literal, `puts("Cocoa")` does the job without an allocation. The two-step version is useful when you've built the name at run time.

## E123. Who took the value?

The passenger asks for a second copy of the ticket. We call the same function twice.

```qq expect-error: E123
import std/str

print_ticket(ticket str.Buf) uses io alloc: puts(ticket)

main() uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 print_ticket(ticket)
 print_ticket(ticket)
```

*Listing 2.4e. Give the same buffer to the printer twice*

```text
main.qq:8:15: error[E123]: use of moved owning value 'ticket'
```

Start at the second call, then look back at the first. The parameter on line 3 has type `str.Buf`. On line 7 the printer takes the buffer by value. When `print_ticket` returns it closes that buffer. By line 8 there's nothing left to hand over.

You could make another buffer. Before you do, look at the body of `print_ticket`. Does it need to change the ticket or keep it after the call?

All the printer does is read the text. Let's lend it the bytes by changing the parameter to `str`.

```qq run
import std/str

print_ticket(ticket str) uses io: puts(ticket)

main() uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 print_ticket(ticket)
 print_ticket(ticket)
```

*Listing 2.4f. Print twice from the same buffer*

You get two lines of `1A Cocoa`. Notice what happened to `uses alloc` on `print_ticket`. The printer no longer has a buffer to close. Both calls borrow the text and `main` closes the buffer once.

## E130. Which operation came last?

It's tempting to read the next program from top to bottom and conclude that it prints Cocoa's name before clearing the ticket.

```qq expect-error: E130
import std/str

main() uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 name=ticket.as_str()[3..]
 defer puts(name)
 ticket.clear()
```

*Listing 2.4g. Save a read for the end of the block*

```text
main.qq:6:13: error[E130]: use of 'name' invalidated by mutation of 'ticket'
main.qq:7:2: note: borrow invalidated here
main.qq:5:2: note: view declared here
```

Put the events in execution order.

1. Line 5 borrows the bytes after the seat code and space.
2. Line 6 schedules a print for later. It hasn't read the name yet.
3. Line 7 clears the buffer. The view is now invalid.
4. On exit the deferred call would try to read that view. That's why the primary location points at `name` on line 6.

Run `qq check --json main.qq` on this version. In the error object, `binding` points to line 5 and `mutation` points to line 7. When several writes could invalidate a view, the compiler can show one representative write. Either location can be absent. `qq explain E130` gives a short reminder of how to read them.

Print the name whilst you still have the ticket.

```qq run playground
import std/str

main() uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 name=ticket.as_str()[3..]
 puts(name)
 ticket.clear()
```

*Listing 2.4h. Finish the read before clearing the buffer*

You'll see `Cocoa`. If you really need to delay printing and reuse the buffer straight away, take an owned copy of just the name before you clear the ticket.

Compare this with `E122`. There the view couldn't be saved in the first place. Here the view started out valid. Something happened to its source before the last read.

## E132. Which arguments overlap?

Let's move one booking from an early sailing to a late one.

```qq expect-error: E132
transfer(src,dst *uint):
 if *src==0: return
 *src-=1
 *dst+=1

main() uses io:
 early=3
 late=1
 transfer(&early,&early)
 print_u(early)
 print_u(late)
```

*Listing 2.4i. Supply the same counter for both jobs*

```text
main.qq:9:18: error[E132]: cannot borrow 'early' as mutable while also borrowed in the same call
main.qq:9:11: note: conflicting operand here
```

Both locations are on line 9. Run `qq check --json main.qq`. The error points to the second argument at column 18. Follow `origin` back to the first one at column 11. `src` points at `early`. So does `dst`. The function would subtract one and add it straight back to the same counter.

We meant to pass the second counter.

```qq run
transfer(src,dst *uint):
 if *src==0: return
 *src-=1
 *dst+=1

main() uses io:
 early=3
 late=1
 transfer(&early,&late)
 print_u(early)
 print_u(late)
```

*Listing 2.4j. Move one booking between two counters*

Both counts are now `2`. This was a typo in the call. You can run into the same problem with two different pointer names if they both point to the same place. Follow the addresses when you compare the arguments.

## E134. What crosses the thread boundary?

The printer fits two tickets on a sheet. A worker can calculate how many sheets we need. Let's give it the whole desk, including a printer that must stay on the thread that owns it.

```qq expect-error: E134
import std/os
import std/par

struct Printer: bound os.ThreadBound
struct Desk:
 printer Printer
 tickets uint

sheets(desk Desk) uint: desk.tickets/2+desk.tickets%2

main()!thread uses alloc sync io:
 desk=Desk{Printer{os.ThreadBound{}},5}
 job=par.go(sheets,desk)?
 print_u(job.join())
```

*Listing 2.4k. Send a thread-bound printer along with the count*

```text
main.qq:13:6: error[E134]: 'par.go' requires a Send type argument, got 'Desk'. Field 'printer.bound' has type 'ThreadBound'.
```

A `Send` value can move to another thread. The error points to `par.go`, but the clue is at the end of the message. Let's follow `printer.bound` through the types.

1. The call passes `desk`, so start at `Desk`.
2. Its `printer` field holds a `Printer`. Look up that record next.
3. Its `bound` field holds `os.ThreadBound`. This marker tells qq that the containing value must stay on its thread.

The check applies to the whole argument even though `sheets` only reads `tickets`.

What does the worker actually need? Send it just the number.

```qq run
import std/os
import std/par

struct Printer: bound os.ThreadBound
struct Desk:
 printer Printer
 tickets uint

sheets(tickets uint) uint: tickets/2+tickets%2

main()!thread uses alloc sync io:
 desk=Desk{Printer{os.ThreadBound{}},5}
 job=par.go(sheets,desk.tickets)?
 print_u(job.join())
```

*Listing 2.4l. Keep the printer at the desk*

Five tickets need two full sheets and one more for the last ticket. You'll see `3`. Try six tickets instead. The last sheet is now full, so you still see `3`. In both cases the worker gets a number and the printer stays at the desk.

## Rules

| Code | First thing to trace |
| --- | --- |
| `E114` | The permission on the pointer or view used for the write |
| `E122` | The owner that must live long enough for the saved view |
| `E123` | The move, close or scheduled cleanup of the owner |
| `E130` | The binding, invalidating operation and last use in execution order |
| `E131` (warning) | Who closes the temporary owner when you borrow from it |
| `E132` | The storage reached by each argument at the call |
| `E134` | The field path or worker effect that prevents transfer or sharing |

## Summary

You've traced six errors back to the code that caused them. In [Concurrency, Send and Sync](concurrency-and-send-sync.md), we'll give two workers access to the same booking. How can we make sure only one of them sells the last seat?
