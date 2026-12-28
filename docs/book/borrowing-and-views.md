# Borrowing and views

The printer only needs the passenger's name. It would be a nuisance to hand over the whole ticket buffer, then ask for it back each time you wanted to change it.

A **borrow** lets you use a value whilst its owner stays responsible for cleanup. Let's start with one number, then borrow part of a record and part of a buffer.

## Give a function access to one value

Suppose three seats are left. We want `show` to tell us how many there are and `sell` to change the count. Let's give both functions a pointer to the same variable, one call at a time.

```qq run playground
show(p const *uint) uses io: print_u(*p)

sell(p *uint):
 if *p>0: *p=*p-1

main() uses io:
 left=3
 show(&left)
 sell(&left)
 show(&left)
```

*Listing 2.2a. Read the number of free seats and sell one*

You'll see `3` followed by `2`. The number in `main` changes even though `sell` returns nothing.

- `&left` takes the address of the local variable. The pointer tells the function which number to use.
- `p const *uint` lets `show` read the number through `*p`. It can't assign to `*p`.
- `p *uint` lets `sell` read and write the number. The assignment goes straight into `left`.

Notice where we put `const`. It's part of the parameter to `show`. The caller can still change `left` once `show` returns. Try starting with `left=0`. The guard in `sell` prevents the subtraction, so both calls to `show` print `0`.

## Borrow through a pointer

Suppose you already have a pointer that lets you change the count. You can lend someone read access through it. This is called **reborrowing**.

Let's save a read-only pointer, sell a seat and try to print the old count. Before you look at the error, ask yourself what we saved. Was it the number three or a way to get back to `left`?

```qq expect-error: E130
main() uses io:
 left=3
 counter=&left
 reading const *uint=counter
 *counter=2
 print_u(*reading)
```

*Listing 2.2b. Read through a pointer after changing its target*

```text
main.qq:6:11: error[E130]: use of 'reading' invalidated by mutation of 'left'
main.qq:5:2: note: borrow invalidated here
main.qq:4:2: note: view declared here
```

Look at the three names in play. You wrote through `counter` on line 5. You're trying to read through `reading` on line 6. Why does the error mention `left`?

Follow `reading` back to `counter`, then follow `counter` back to `&left`. Both pointers lead to the same variable. Writing through one has invalidated the borrow you made through the other.

Finish the read before you write.

```qq run
main() uses io:
 left=3
 counter=&left
 reading const *uint=counter
 print_u(*reading)
 *counter=2
 print_u(*counter)
```

*Listing 2.2c. Use the read-only pointer for the last time*

```svg diagram
<svg viewBox="0 0 436 165">
  <title>The read-only borrow ends before the counter changes from 3 to 2</title>
  <text class="note" x="12" y="23">Earlier</text>
  <text class="note" x="424" y="23" text-anchor="end">Later</text>
  <path class="edge" d="M 14 35 H 421 M 414 29 L 421 35 L 414 41"/>
  <rect class="node" x="12" y="51" width="209" height="46" rx="7"/>
  <text class="label" x="116" y="80" text-anchor="middle">*reading gives 3</text>
  <rect class="accent" x="235" y="106" width="189" height="46" rx="7"/>
  <text class="label" x="330" y="135" text-anchor="middle">*counter=2</text>
  <path class="edge" d="M 221 97 V 130 H 235"/>
  <text class="note" x="210" y="136" text-anchor="end">Last read</text>
</svg>
```

You'll see `3` and then `2`. Notice that the name `reading` is still in scope when you store `2`. The **scope** of a name tells you where you can refer to it. The **lifetime** of a borrow tells you how long you need the borrowed storage to stay valid. Here the last use of `reading` is the first print. That's where this borrow can end.

What if you really need the old count **after** the sale? Go back to Listing 2.2b. Replace `reading const *uint=counter` with `before=*counter` and the last line with `print_u(before)`. You'll see `3`. This time you kept the number itself.

## Borrow parts of a record

When you sell a seat, one count goes up and another goes down. Can you lend both counts to the same function?

```qq run playground
struct Sailing: booked,free uint

sell(booked,free *uint):
 if *free==0: return
 *free=*free-1
 *booked=*booked+1

main() uses io:
 boat=Sailing{7,3}
 sell(&boat.booked,&boat.free)
 with &boat
 print_u(booked)
 print_u(free)
```

*Listing 2.2d. Update two fields of one sailing*

You get `8` and `2`. A **projection** picks out part of a value. Here, `boat.booked` and `boat.free` start from the same record but pick out separate numbers. The checker can see that the two writable arguments are disjoint.

```svg diagram
<svg viewBox="0 0 440 178">
  <title>The two arguments to sell point to different fields of boat</title>
  <rect class="node" x="12" y="9" width="416" height="96" rx="9"/>
  <text class="label" x="220" y="32" text-anchor="middle">boat</text>
  <rect class="accent" x="24" y="44" width="188" height="49" rx="6"/>
  <rect class="accent" x="228" y="44" width="188" height="49" rx="6"/>
  <text class="label" x="118" y="74" text-anchor="middle">booked</text>
  <text class="label" x="322" y="74" text-anchor="middle">free</text>
  <path class="edge" d="M 118 135 V 99 M 112 106 L 118 99 L 124 106 M 322 135 V 99 M 316 106 L 322 99 L 328 106"/>
  <text class="note" x="118" y="159" text-anchor="middle">First argument</text>
  <text class="note" x="322" y="159" text-anchor="middle">Second argument</text>
</svg>
```

The line `with &boat` lets you refer to the fields by name for the rest of this block. `print_u(free)` reads `boat.free`. There's still just one `boat`. If the fields themselves held pointers, the two pointers could lead to the same number. Separate fields alone wouldn't settle that question.

### When a saved pointer is harder to check

Try keeping a pointer to one field whilst you write the other.

```qq expect-error: E130
struct Sailing: booked,free uint

main() uses io:
 boat=Sailing{7,3}
 booked=&boat.booked
 boat.free=2
 print_u(*booked)
 print_u(boat.free)
```

*Listing 2.2e. Keep an address across a field assignment*

```text
main.qq:7:11: error[E130]: use of 'booked' invalidated by mutation of 'boat'
main.qq:6:2: note: borrow invalidated here
main.qq:5:2: note: view declared here
```

You might wonder why Listing 2.2d worked. After all, we know that changing `boat.free` leaves `boat.booked` alone.

Look at the name in the error. It's `boat`. For this saved pointer the current checker treats the write on line 6 as a change to the whole record. In the direct call to `sell`, it could check the two arguments together and see that the fields were separate.

You only need the booked count for this report. Copy that number.

```qq run
struct Sailing: booked,free uint

main() uses io:
 boat=Sailing{7,3}
 booked=boat.booked
 boat.free=2
 print_u(booked)
 print_u(boat.free)
```

*Listing 2.2f. Keep a count for the report*

This prints `7` and `2`. If you do need the address, take it after updating `boat.free`.

## Give the printer just the name

A **slice** carries a pointer to a sequence of elements and its length. `[]T` lets you change the elements. `const []T` lets you read them. A `str` is a read-only view of bytes. You can pass it where a `const []byte` is expected.

```qq run playground
import std/str

main() uses io alloc:
 ticket=str.buf_from("1A Cocoa")
 text str=ticket
 name=text[3..]
 data const []byte=name
 print_u(data.len)
 puts(name)
 ticket.push(" boarded")
 puts(ticket)
```

*Listing 2.2g. Read part of the ticket and reuse the buffer*

Start at byte zero. The first three bytes are `1`, `A` and a space. The range `[3..]` starts at byte three and runs to the end. The program prints `5`, `Cocoa` and `1A Cocoa boarded`. The length is in bytes. A single letter can take more than one byte.

Look closely at `text str=ticket`. The type tells qq to borrow the buffer's bytes. You could also write `text=ticket.as_str()`. With just `text=ticket`, you'd move the buffer.

The views `text`, `name` and `data` all lead back to `ticket`. None of them copies the passenger's name. Once you've finished printing it, `ticket.push` can grow the buffer. A saved view into the old storage would be a problem if growth moved the bytes.

## Split a slice for a call

Our records for two sailings sit next to each other in an array. The first two numbers count adults and children on the early ferry. The next two count them on the late ferry. Let's add the late counts into the early ones.

```qq expect-error: E132
add(dst []uint,src const []uint):
 for i,v in src:
  dst[i]+=v

main() uses io:
 seats=[3,2,1,2]
 add(seats[..2],seats[1..3])
 print_u(seats[0])
 print_u(seats[1])
```

*Listing 2.2h. Overlap the two ranges by one element*

```text
main.qq:7:17: error[E132]: cannot borrow 'seats' as mutable while also borrowed in the same call
main.qq:7:6: note: conflicting operand here
```

The two locations on line 7 point to the arguments of `add`. Let's work out which elements each one can reach. Remember that a range leaves out its upper bound.

1. `seats[..2]` lends indices 0 and 1 to `dst` for writing.
2. `seats[1..3]` lends indices 1 and 2 to `src` for reading.
3. Both include `seats[1]`. Either argument would be fine on its own, but the call needs them together.

Use the same split point for the end of one range and the start of the next.

```qq run
add(dst []uint,src const []uint):
 for i,v in src:
  dst[i]+=v

main() uses io:
 seats=[3,2,1,2]
 split uint=2
 early=seats[..split]
 late=seats[split..]
 add(early,late)
 print_u(early[0])
 print_u(early[1])
```

*Listing 2.2i. Borrow two adjacent ranges*

The results are `4` and `4`. The first element of `late` is `seats[2]`. It contributes one adult to the three already in `early[0]`.

For this direct call, use one local array or slice of numbers or booleans, a stable `uint` split point and a function that keeps neither slice. The checker can lose the proof if you change the split point between the two slices. Two read-only arguments may overlap. If either argument needs to write, the checker needs evidence that the ranges are separate.

The split proves separation. It doesn't prove the halves are equally long. Here we chose two pairs. With other inputs you'd also want to check that `dst` has room for every element of `src`. Ordinary indexing still checks bounds in a release build unless the compiler has proved the access safe.

## Borrow an element of a vector

Like a buffer, a vector can grow. An address such as `&seats[0]` points into the storage the vector has right now.

```qq expect-error: E130
import std/vec

main() uses io alloc:
 seats=vec.new<uint>()
 seats.push(3)
 first=&seats[0]
 seats.push(2)
 print_u(*first)
```

*Listing 2.2j. Save a pointer before a push*

```text
main.qq:8:11: error[E130]: use of 'first' invalidated by mutation of 'seats'
main.qq:7:2: note: borrow invalidated here
main.qq:6:2: note: view declared here
```

The first number is still at index zero. Why can't we read it?

An index tells you **which** element you want. A pointer tells you **where** that element is. When a vector fills up, `push` can move the elements to a larger allocation. The checker treats the push on line 7 as invalidating `first` even if the vector has room this time.

Let's take the pointer once we've finished adding elements.

```qq run
import std/vec

main() uses io alloc:
 seats=vec.new<uint>()
 seats.push(3)
 seats.push(2)
 first=&seats[0]
 *first=4
 row const []uint=seats
 print_u(row[0])
 edit=seats.as_slice()
 edit[1]=1
 print_u(seats[1])
```

*Listing 2.2k. Use one view at a time*

Follow the three borrows in order.

1. `&seats[0]` gives you a pointer to one element. You use it to store `4`.
2. The type in `row const []uint=seats` borrows the vector for reading. The first print gives `4`.
3. After that read, `as_slice()` lends a writable slice. You change the second element through `edit`, so the final print gives `1`.

If you need the value as it was before a push, copying a number with `first=seats[0]` also works. If you save an index to look it up again, check that it still identifies the item you meant. Removing an earlier element can change that.

## Read a hold or take it

In [Listing 1.4a](optionals-and-errors.md#keep-zero), you used `if` to read an optional byte. You could copy that byte. What happens when the optional contains [a hold on a seat](ownership-and-cleanup.md#watch-cleanup-happen)?

Our booking desk can hold one seat at a time. Let's print the seat number. This time we'll have `close` print `released` so we can tell when the seat becomes available again.

```qq expect-error: E123
struct Hold: seat str

Hold.close() uses io: puts("released")

struct Desk: hold ?Hold

main() uses io:
 desk=Desk{Hold{"1A"}}
 if h=desk.hold: puts(h.seat)
```

*Listing 2.2l. Try to read a hold directly from a field*

```text
main.qq:9:7: error[E123]: cannot move this owning optional. For read-only access, bind a const pointer to the record ('p const *Record'), then use 'if value = p.field:'
```

Notice where the compiler points on line 9. The body only reads the seat number, but `if h=desk.hold` asks to move the hold out of a field. The desk still has to clean up that field. If we take the hold, we need to leave something in its place.

Let's look up the seat first and then take the hold from the desk. Which word will you see first, `released` or `empty`?

```qq run
import std/opt

struct Hold: seat str

Hold.close() uses io: puts("released")

struct Desk: hold ?Hold

main() uses io:
 desk=Desk{Hold{"1A"}}
 r const *Desk=&desk
 if h=r.hold: puts(h.seat)
 if mine=opt.take(&desk.hold): puts(mine.seat)
 if desk.hold==none: puts("empty")
 else: puts("held")
```

*Listing 2.2m. Borrow the hold, then take it and leave the field empty*

You'll see `1A`, `1A`, `released` and `empty`. Let's follow the two bindings.

1. On line 12, `if h=r.hold` borrows the hold through `r`, a read-only pointer to the desk. We print `h.seat`. The desk still owns the hold when the body ends.
2. We've finished reading through `r`, so on line 13 we can give `opt.take` a writable pointer to the field. It leaves `none` there and returns the old optional. This time `mine` owns the hold. We print the seat again and `mine` closes at the end of the `if` body.

Try replacing just `opt.take(&desk.hold)` with `r.hold`. You still see `1A` twice. Now the last two lines are `held` and `released`. Both reads leave the hold with the desk, which releases it when `main` returns.

## Rules

- Use `const *T` for a read and `*T` when you also need to write. For a sequence, use `const []T` or `[]T`.
- Finish using views before an operation that might invalidate them. Borrow again afterwards if you need the new data.
- Give a call separate fields or adjacent ranges when it needs to write through one of several arguments.
- To read an owning optional field, use `if` through a `const` pointer to the record. To take the value and leave `none`, use `opt.take` from `std/opt`.

## Summary

You've followed a borrow from one statement to the next. What if the printer reads a name on one branch and the booking changes on another? In [Control-flow safety](control-flow-safety.md), you'll trace both paths and see when they meet.
