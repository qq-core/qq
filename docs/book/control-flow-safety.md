# Control-flow safety

The printer has borrowed the name on Cocoa's ticket. What if Pip takes her seat before we print it? Let's follow the borrow through an `if` to see when it's safe to use.

## Draw the paths to a read

Save Listing 2.3a as `main.qq` and run `qq check main.qq`. As you read the two calls, ask yourself which one could reach `puts` with a change of passenger.

```qq expect-error: E130
print_ticket(swap bool) uses io:
 seat="Cocoa"
 name=&seat
 if swap:
  seat="Pip"
 puts(*name)

main() uses io:
 print_ticket(false)
 print_ticket(true)
```

*Listing 2.3a. Change the booking on one path*

```text
main.qq:6:8: error[E130]: use of 'name' invalidated by mutation of 'seat'
main.qq:5:3: note: borrow invalidated here
main.qq:3:2: note: view declared here
```

Read the locations from the bottom up. Line 3 takes the address of the variable `seat`. Line 5 replaces the string in that variable. Line 6 tries to read through the old pointer. Both string literals are still available. It's the **variable holding the choice** that changed.

The control-flow safety checker has to consider every path that can reach line 6. One of them is enough to rule out the read.

```svg diagram
<svg viewBox="0 0 434 273">
  <title>Both branches reach the read. Replacing the seat on one branch invalidates the borrow at the join.</title>
  <rect class="node" x="108" y="7" width="218" height="45" rx="7"/>
  <text class="label" x="217" y="35" text-anchor="middle">Borrow seat</text>
  <path class="edge" d="M 217 52 V 77 H 108 V 108 M 102 101 L 108 108 L 114 101 M 217 77 H 326 V 108 M 320 101 L 326 108 L 332 101"/>
  <text class="note" x="96" y="93" text-anchor="end">Keep</text>
  <text class="note" x="338" y="93">Swap</text>
  <rect class="node" x="9" y="114" width="198" height="46" rx="7"/>
  <text class="label" x="108" y="143" text-anchor="middle">No write</text>
  <rect class="accent" x="227" y="114" width="198" height="46" rx="7"/>
  <text class="label" x="326" y="143" text-anchor="middle">Write “Pip”</text>
  <path class="edge" d="M 108 160 V 189 H 326 V 160 M 217 189 V 212 M 211 205 L 217 212 L 223 205"/>
  <text class="note" x="96" y="185" text-anchor="end">Valid</text>
  <text class="note" x="338" y="185">Invalid</text>
  <rect class="accent" x="108" y="218" width="218" height="46" rx="7"/>
  <text class="label" x="217" y="247" text-anchor="middle">Read *name?</text>
</svg>
```

Let the desk that changes the booking print its own ticket and return.

```qq run playground
print_ticket(swap bool) uses io:
 seat="Cocoa"
 name=&seat
 if swap:
  seat="Pip"
  return puts(seat)
 puts(*name)

main() uses io:
 print_ticket(false)
 print_ticket(true)
```

*Listing 2.3b. Return before the paths meet*

You'll see `Cocoa` and `Pip`. On the swap path, the desk reads `seat` directly and returns. On the other path, the pointer is still valid. Only that second path reaches `puts(*name)`.

Save the working version as `main.qq` and try this command.

```sh
qq view --flow print_ticket main.qq
```

It prints the control flow in Mermaid text. You can add the ownership facts as you trace each path. Look for the branch at `L4` and two separate returns at `L6` and `L7`. There's no arrow from the first return to the second. You could also decide who gets the seat before you take its address. That way both paths can use the same print statement.

## What the checker needs to remember

Break a function into **blocks**. Within a block, operations run in order. A branch gives you a choice of outgoing edges. At a **join**, several edges lead into one block. A return leaves the function, and a loop can take you back to a block you've seen before.

Now mark what each operation does to the values you care about. That gives you a useful model of the **ownership graph**. The checker does this work at compile time. You don't need a lifetime parameter on `print_ticket`.

- A new local binding introduces a place to keep a value. A field or an index can name a smaller place inside it.
- A borrow connects a pointer or view to the storage it depends on. Copying the view keeps that connection.
- A move changes who is responsible for cleanup. A close ends that responsibility and can invalidate views.
- A write can invalidate a borrow. A later read needs a valid source on every path that reaches it.

You can work forwards from a borrow to see what might change its source. You can also work backwards from a use to see where the borrow still matters. A value is **live** at a point if some path from there can use that value before replacing it. This is why a borrow can end at its last use even when the local name is still in scope. Remember to count reads in deferred statements and on the next trip round a loop.

## Follow a pointer when its target changes

Two pointers **alias** when they refer to the same storage. The checker's **aliasing model** has to track which place each pointer might mean. A single name can refer to different places on different paths.

```qq expect-error: E130
show(swap bool) uses io:
 first="Cocoa"
 second="Pip"
 name=&first
 if swap: name=&second
 first="Dot"
 puts(*name)

main() uses io:
 show(false)
 show(true)
```

*Listing 2.3c. Replace a possible target after a join*

```text
main.qq:7:8: error[E130]: use of 'name' invalidated by mutation of 'first'
main.qq:6:2: note: borrow invalidated here
main.qq:4:2: note: view declared here
```

The write on line 6 is outside the `if`. To see why that matters, stop just before the write and ask where `name` points. Try both values of `swap`.

| Path | Target of `name` | Does writing `first` affect it? |
| --- | --- | --- |
| Keep the booking | `first` | Yes |
| Swap | `second` | No |

Suppose Dot only gets the first seat when the original booking changes. Put the assignment on that path, just after redirecting the pointer.

```qq run
show(swap bool) uses io:
 first="Cocoa"
 second="Pip"
 name=&first
 if swap:
  name=&second
  first="Dot"
 puts(*name)

main() uses io:
 show(false)
 show(true)
```

*Listing 2.3d. Write the old target only after redirecting the pointer*

On the swap path, the assignment to `name` replaces its old connection to `first`. The write now happens whilst `name` can only point to `second`. On the other path there's no write. After the join you still have two possible targets, but both paths supply a valid pointer. The program prints `Cocoa` and `Pip`.

## Who cleans up after a join?

The printer might be offline. Send the ticket if the printer is online and show the held ticket at the desk otherwise. Can we put the desk's read after the `if`?

```qq expect-error: E123
import std/str

send(ticket str.Buf) uses io alloc: puts(ticket)

dispatch(online bool) uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 if online: send(ticket)
 else: puts("held")
 puts(ticket)

main() uses io alloc:
 dispatch(true)
 dispatch(false)
```

*Listing 2.3e. Read the ticket after only one branch sends it*

```text
main.qq:9:7: error[E123]: use of moved owning value 'ticket'
```

Look at line 7. When `online` is true, the call moves the buffer into `send`. When `online` is false, line 8 prints `held` and `dispatch` still owns the buffer. Line 9 runs on both paths. The checker has to account for the path where the ticket is already gone.

Put the read on the path that keeps the ticket.

```qq run
import std/str

send(ticket str.Buf) uses io alloc: puts(ticket)

dispatch(online bool) uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 if online: send(ticket)
 else:
  puts("held")
  puts(ticket)

main() uses io alloc:
 dispatch(true)
 dispatch(false)
```

*Listing 2.3f. Read the ticket on the branch that keeps it*

The first call prints `1A Cocoa` and `send` closes the buffer. The second prints `held` and then `1A Cocoa`. This time `dispatch` closes the buffer when it returns.

Cleanup can be correct on both paths. qq can emit a close where the owner is known to be live, or keep a flag to decide whether a close is still due. The flag only tracks cleanup. It can't keep borrowed data alive.

### Follow the storage through a move

A move can leave the borrowed bytes exactly where they were. Try this direct move between two local buffers.

```qq run
import std/str

main() uses alloc io:
 pending=str.buf_from("1A Cocoa")
 name=pending.as_str()[3..]
 ready=pending
 pending=str.buf_from("1B Pip")
 puts(name)
 puts(ready)
 puts(pending)
```

*Listing 2.3g. Reuse the old variable after transferring its allocation*

You'll get `Cocoa`, `1A Cocoa` and `1B Pip`. The view `name` starts three bytes into the first allocation. When you move the buffer directly into `ready`, the owner changes and the bytes stay put. Reusing `pending` for a different buffer leaves those bytes alone.

Remember the two ways to borrow a buffer in [Listing 2.2g](borrowing-and-views.md#give-the-printer-just-the-name)? Replace `name=pending.as_str()[3..]` with two lines, `text str=pending` followed by `name=text[3..]`. Run `qq check --json main.qq`. The `E130` error points to `puts(name)`. Look at `mutation`. It points to `ready=pending`, one line before you reuse `pending`.

Now change just the first of those two lines to `text=pending.as_str()`. The check passes. Here the checker can follow the view through the move when you call `.as_str()` explicitly. You can also borrow after the move. Put both lines just below `ready=pending` and start with `text str=ready`. Either way, you'll see the same three lines of output.

## Which field does a method change?

A desk keeps the ticket and a count of how many times it's been printed. We'd like to borrow the name, update the counter and then use the name.

```qq run
import std/str

struct Desk:
 ticket str.Buf
 copies uint

Desk.name() str: ticket.as_str()[3..]
Desk.stamp(): copies++

main() uses io alloc:
 desk=Desk{str.buf_from("1A Cocoa"),0}
 name=desk.name()
 desk.stamp()
 puts(name)
 print_u(desk.copies)
```

*Listing 2.3h. Keep a view of one field whilst updating another*

The output is `Cocoa` and `1`. The two methods use the same receiver. To see why the write is allowed, save this listing as `main.qq` and ask about each method.

```sh
qq ownership Desk.name --json main.qq
qq ownership Desk.stamp --json main.qq
```

In both reports, `self` means the desk you called the method on. Let's read the reports together.

- For `name`, `"return_from":["self"]` tells you the view comes from the desk. `"return_field":"ticket"` narrows it down to the buffer.
- For `stamp`, `"may_mutate":["self"]` says the desk can change. `"scalar_only":["self"]` tells you that this method only writes scalar data. Here it increments `copies`.

Now you can see why the view survives the call. The only write leaves the bytes of the ticket alone. If `stamp` appended to the buffer, you'd have to finish reading the name first.

## Follow a view through two calls

How does the caller know where a returned view came from? Let's give the printer an original ticket and a reprint. In this example both ticket strings start with a two-byte seat code and a space.

```qq run
import std/str

pick(original,reprint str) str: reprint

passenger(a,b str) str: pick(a,b)[3..]

main() uses io alloc:
 first=str.buf_from("1A Cocoa")
 last=str.buf_from("1A Pip")
 name=passenger(first,last)
 first.clear()
 puts(name)
```

*Listing 2.3i. Use the name from the reprint*

This prints `Pip`. You can clear `first` because the returned name borrows only from `last`. Replace `main.qq` with this listing and check both functions.

```sh
qq ownership pick main.qq
qq ownership passenger main.qq
```

The checker computes **interprocedural function summaries**. Each summary records facts a caller needs, such as which inputs can contribute to a returned view, which can be changed and whether a reference can be stored through another argument.

1. `pick` returns its second parameter. Its report says `return_from=[reprint]`.
2. `passenger` supplies `b` as that parameter. Slicing the result keeps the same source. Its report says `return_from=[b]`.
3. `main` supplies `last` for `b`. The result depends on `last`.

Now give `pick` a fallback. Leave the type of every function unchanged.

```qq expect-error: E130
import std/str

pick(original,reprint str) str:
 if reprint.len>0: reprint else: original

passenger(a,b str) str: pick(a,b)[3..]

main() uses io alloc:
 first=str.buf_from("1A Cocoa")
 last=str.buf_from("1A Pip")
 name=passenger(first,last)
 first.clear()
 puts(name)
```

*Listing 2.3j. Fall back to the original ticket*

```text
main.qq:13:7: error[E130]: use of 'name' invalidated by mutation of 'first'
main.qq:12:2: note: borrow invalidated here
main.qq:11:2: note: view declared here
```

Look again at the two buffers in `main`. The reprint has Pip's name on it. Why should clearing `first` matter? The summary has to describe `pick` for other inputs too. Either ticket can now supply the name. Let's finish printing before we clear the original.

```qq run
import std/str

pick(original,reprint str) str:
 if reprint.len>0: reprint else: original

passenger(a,b str) str: pick(a,b)[3..]

main() uses io alloc:
 first=str.buf_from("1A Cocoa")
 last=str.buf_from("1A Pip")
 name=passenger(first,last)
 puts(name)
 first.clear()
```

*Listing 2.3k. Finish reading before clearing either source*

This prints `Pip`. Save the fixed version and run `qq ownership passenger main.qq` again. You'll now see `return_from=[a,b]`, even though you never edited `passenger`. Try replacing `"1A Pip"` with `""`. Which name do you expect? You'll see `Cocoa`. That's the other source in the report.

## Why a loop needs another look

```qq expect-error: E130
main() uses io:
 seat="Cocoa"
 name=&seat
 for next in ["Pip","Dot"]:
  puts(*name)
  seat=next
 puts(seat)
```

*Listing 2.3l. Borrow once for two changes of passenger*

```text
main.qq:5:9: error[E130]: use of 'name' invalidated by mutation of 'seat'
main.qq:6:3: note: borrow invalidated here
main.qq:3:2: note: view declared here
```

How can line 6 invalidate a read on line 5? Follow the arrow back to the start of the loop.

```svg diagram
<svg viewBox="0 0 408 253">
  <title>The write to seat on line 6 can reach the read on line 5 in the next iteration</title>
  <text class="note" x="122" y="21" text-anchor="middle">Initial borrow</text>
  <path class="edge" d="M 122 31 V 50 M 116 43 L 122 50 L 128 43"/>
  <rect class="node" x="12" y="56" width="220" height="42" rx="7"/>
  <text class="label" x="122" y="83" text-anchor="middle">Another passenger?</text>
  <path class="edge" d="M 122 98 V 122 M 116 115 L 122 122 L 128 115 M 232 77 H 283 M 276 71 L 283 77 L 276 83"/>
  <text class="note" x="137" y="116">Yes</text>
  <text class="note" x="292" y="83">No, exit</text>
  <rect class="node" x="12" y="128" width="220" height="42" rx="7"/>
  <text class="label" x="122" y="155" text-anchor="middle">Line 5 reads *name</text>
  <path class="edge" d="M 122 170 V 194 M 116 187 L 122 194 L 128 187"/>
  <rect class="accent" x="12" y="200" width="220" height="42" rx="7"/>
  <text class="label" x="122" y="227" text-anchor="middle">Line 6 writes seat</text>
  <path class="edge" d="M 232 221 H 387 V 39 H 162 V 51 M 156 44 L 162 51 L 168 44"/>
  <text class="note" x="309" y="153" text-anchor="middle">Next time</text>
</svg>
```

1. On entry from line 3, the borrow is valid.
2. After one trip through the body, `seat=next` has invalidated it. The loop can now start with an invalid borrow too.
3. At the next visit, the same two possibilities reach the loop header. Following the loop again adds no new information.

We've reached a **fixed point**. The fixed-point solver revisits a block when the facts reaching it change. Here the second trip adds nothing, so the solver can stop. It doesn't need to go round once for every passenger. If it can't reach a stable answer within its limit, it can reject the loop.

The same idea applies to calls. Think back to `pick`. When its summary changed, we had to look at `passenger` again. Now imagine two functions that call each other. The checker can keep updating their summaries until neither one changes.

Borrow inside the loop so that every read starts with a fresh pointer.

```qq run playground
main() uses io:
 seat="Cocoa"
 for next in ["Pip","Dot"]:
  name=&seat
  puts(*name)
  seat=next
 puts(seat)
```

*Listing 2.3m. Borrow once per iteration*

Now you'll see `Cocoa`, `Pip` and finally `Dot`. The name you read on one trip has no use on the next. Save this version, try `qq view --flow main main.qq` and look for the arrow that goes back to the branch.

## Can the borrow leave the function?

In Listing 2.3i, `passenger` could return a view because the caller supplied the ticket. What if the function builds the ticket itself?

```qq expect-error: E122
import std/str

make_ticket(name str) str uses alloc:
 ticket=str.buf_from("1A ")
 ticket.push(name)
 ticket.as_str()

main() uses io alloc:
 puts(make_ticket("Cocoa"))
```

*Listing 2.3n. Return a view of a local buffer*

```text
main.qq:6:2: error[E122]: returned value refers to local or temporary storage (return str.Buf and take the view in the caller)
main.qq:4:2: note: local 'ticket' declared here
```

Does it help that you pass the result straight to `puts`? First `make_ticket` has to return. Its local buffer would close on the way out, before `puts` could read a single byte. The literal `"Cocoa"` lasts for the whole program, but `ticket.as_str()` borrows the copy in the buffer.

Return the buffer and borrow it in the caller.

```qq run
import std/str

make_ticket(name str) str.Buf uses alloc:
 ticket=str.buf_from("1A ")
 ticket.push(name)
 ticket

main() uses io alloc:
 ticket=make_ticket("Cocoa")
 puts(ticket.as_str())
```

*Listing 2.3o. Let the caller take the buffer*

This prints `1A Cocoa`. Run `qq ownership make_ticket --json main.qq`. You'll see `"return_owning":true` and `"return_from":[]`. The caller gets its own buffer. There's no borrow of `name` to keep track of after the call.

### What if there's no return value?

The ticket office has a screen. We can put a message on it by storing a view in a field. Before you run the next check, try to find the line where the screen starts to depend on the ticket.

```qq expect-error: E130
import std/str

struct Screen: line str

post(screen *Screen,ticket str): screen.line=ticket

main() uses io alloc:
 screen=Screen{""}
 ticket=str.buf_from("1A Cocoa")
 post(&screen,ticket)
 ticket.clear()
 puts(screen.line)
```

*Listing 2.3p. Clear the ticket whilst the screen still needs it*

```text
main.qq:12:7: error[E130]: use of 'screen' invalidated by mutation of 'ticket'
main.qq:11:2: note: borrow invalidated here
main.qq:8:2: note: view declared here
```

Line 8 declares `screen` with an empty message. The note points there because that's where you introduced the binding. The connection to `ticket` starts on line 10. The call to `post` writes a view into `screen.line`. Clearing the ticket on line 11 invalidates the message that line 12 tries to print.

Let's display the ticket, then replace the screen's message before we reuse the buffer.

```qq run playground
import std/str

struct Screen: line str

post(screen *Screen,ticket str): screen.line=ticket

main() uses io alloc:
 screen=Screen{""}
 ticket=str.buf_from("1A Cocoa")
 post(&screen,ticket)
 puts(screen.line)
 screen=Screen{"Boarding"}
 ticket.clear()
 puts(screen.line)
```

*Listing 2.3q. Change the message before clearing the ticket*

You get `1A Cocoa` and then `Boarding`. The second read uses the new record. Its message comes from a literal, so clearing the buffer leaves it alone.

Save the working version and run `qq ownership post --json main.qq`. Here's how to read the three parts that matter.

- `"return_from":[]` says no input supplies a view through the return value.
- `"may_mutate":["screen"]` tells you which argument the call can change.
- `"may_store":[{"into":"screen","from":["ticket"]}]` says the call can store a view of `ticket` in `screen`. Follow that view to the next read.

When you trace a borrow across a call, check both ways out. A function can return a view or leave it in an argument.

## When does the last read finish?

The desk needs a stub that says `Copy for Cocoa`. Let's append the name from the ticket to the stub, then clear the ticket for the next passenger. Before you run `qq check main.qq`, see if you can spot the mistake in the call to `label`.

```qq expect-error: E132
import std/str

struct Desk:
 ticket str.Buf
 stub str.Buf

label(dst *str.Buf,name str) uses alloc: dst.push(name)

main() uses alloc io:
 desk=Desk{str.buf_from("1A Cocoa"),str.buf_from("Copy for ")}
 name=desk.ticket.as_str()[3..]
 label(&desk.ticket,name)
 desk.ticket.clear()
 puts(desk.stub)
```

*Listing 2.3r. Append a name to a ticket stub*

```text
main.qq:12:21: error[E132]: cannot borrow 'desk' as mutable while also borrowed in the same call
main.qq:12:8: note: conflicting operand here
```

Line 12 is the last use of `name`. Why doesn't that help? Follow the two arguments back to their storage. At column 8 we give `label` permission to change `desk.ticket`. At column 21 we pass `name`, a view into that same buffer. Passing the view doesn't copy the bytes. The call still needs to read them as it appends to the buffer.

We meant to write to the stub. Change just the first argument.

```qq run
import std/str

struct Desk:
 ticket str.Buf
 stub str.Buf

label(dst *str.Buf,name str) uses alloc: dst.push(name)

main() uses alloc io:
 desk=Desk{str.buf_from("1A Cocoa"),str.buf_from("Copy for ")}
 name=desk.ticket.as_str()[3..]
 label(&desk.stub,name)
 desk.ticket.clear()
 puts(desk.stub)
```

*Listing 2.3s. Read from the ticket and write to the stub*

Save this version and try `qq run main.qq`. You'll see `Copy for Cocoa`. Run `qq ownership label --json main.qq` and look for `"may_mutate":["dst"]`. Now `dst` points to `desk.stub`. Each buffer owns its own bytes. Once `label` has copied the name, we can clear the ticket.

Try adding `puts(name)` just after `desk.ticket.clear()`. Run `qq check main.qq` again. This time you'll get `E130` at the new read. The two arguments to `label` are fine. It's the clear on line 13 that invalidates `name` before you read it on line 14. Move `puts(name)` just above the clear and you'll see `Cocoa` followed by `Copy for Cocoa`.

### What reaches the outer call?

Let's print the seat code again on a tear-off stub. This time the ticket and the stub share one buffer. We'd like to print `1A Cocoa | 1A`. Can we read the code and append it in one line?

```qq expect-error: E132
import std/str

seat(ticket str) str:
 end=str.find(ticket," ")??ticket.len
 ticket[..end]

main() uses alloc io:
 ticket=str.buf_from("1A Cocoa | ")
 ticket.push(seat(ticket))
 puts(ticket)
```

*Listing 2.3t. Pass a view back to the buffer it came from*

```text
main.qq:9:14: error[E132]: cannot borrow 'ticket' as mutable while also borrowed in the same call
main.qq:9:2: note: conflicting operand here
```

The call to `seat` finishes before `push` starts. Why is there still a conflict? At column 2, `ticket` is the buffer that `push` can change. At column 14, `seat(ticket)` returns a view of the bytes up to the first space, or the whole ticket if there's no space. To append the code, `push` still needs to read from that same buffer through the view.

The buffer already has the bytes. Let's tell it which ones to copy. The method `extend_from_within(lo,hi)` appends a copy of the range `[lo..hi]`.

```qq run
import std/str

seat(ticket str) str:
 end=str.find(ticket," ")??ticket.len
 ticket[..end]

main() uses alloc io:
 ticket=str.buf_from("1A Cocoa | ")
 ticket.extend_from_within(0,seat(ticket).len)
 puts(ticket)
```

*Listing 2.3u. Pass two byte offsets to the same buffer*

Save Listing 2.3u as `main.qq` and run `qq ownership seat main.qq`. You'll see `return_from=[ticket]`. The helper still returns a view. What's changed is how long we need it.

1. qq reserves the address of the `ticket` variable whilst it checks the arguments.
2. We read `.len` from the view that `seat` returns. That's the last use of the view.
3. The method receives two numbers, `0` and `2`. It can grow the buffer if it needs to, then copy bytes 0 and 1 to the end.

Run `qq run main.qq` to see `1A Cocoa | 1A`. Try changing `1A Cocoa` to `12B Pip`. What should the second offset be now? Put `end=seat(ticket).len` on a line of its own, print it with `print_u(end)` and call `ticket.extend_from_within(0,end)`. You'll see `3` followed by `12B Pip | 12B`.

## Where the proof stops

The checker can keep paths your program never takes. It can lose detail when a call target is unknown or two sources meet. There's a size limit too. Write summaries have 64 slots, one for the receiver. Beyond 63 explicit parameters, information is merged. `qq ownership` itself reports on functions with up to 63 explicit parameters.

## Rules

- At a join, check every incoming path that can reach the use. A path that returns earlier never reaches the join.
- If one branch moves an owner, keep reads of that value on paths that still own it.
- Follow a pointer to its possible targets and a view to its backing storage. Look at the fields a method reads and writes.
- Count the next iteration and deferred work when you look for the last use.
- For `E132`, compare the receiver and arguments when the call starts. For `E130`, trace the borrow from the change to the later use.

## Summary

You can now follow a view through a branch, round a loop and across a call. Each time, ask which storage the next read will need. In [the diagnostics walkthrough](diagnostics-walkthrough.md), you'll use the compiler's locations to trace a conflict back to its cause.
