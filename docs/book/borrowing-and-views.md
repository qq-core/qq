# Borrowing and views

The printer only needs the passenger's name. It would be a nuisance to hand over the whole ticket buffer, then ask for it back each time you wanted to change it.

A **borrow** lets you use a value whilst its owner stays responsible for cleanup. Let's start with one number, then borrow part of a record and part of a buffer.

## Give a function access to one value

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

A read-only pointer limits what you can do through that pointer. You can still change `left` after the call to `show` has finished.

## Borrow through a pointer

Suppose the ticket office already has a writable pointer. It can lend read access through it. This is called **reborrowing**. Does saving that pointer also save the old count?

```qq expect-error: E130
main() uses io:
 left=3
 counter=&left
 reading const *uint=counter
 *counter=2
 print_u(*reading)
```

*Listing 2.2b. Read through a pointer after changing its target*

The compiler reports `E130`, `use of 'reading' invalidated by mutation of 'left'`. Notice the three names. You wrote through `counter`, you're reading through `reading` and the diagnostic names `left`. Both pointers lead to that same variable.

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

Both bindings are still in scope when you store `2`. What matters here is that you've finished using `reading`. If you need to print the old count later, save the number with `before=*counter`.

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

Here qq reports `E130`, `use of 'booked' invalidated by mutation of 'boat'`. You can see that changing the number of free seats leaves the other number alone. The current checker treats this write as a change to the whole record for the saved pointer. In the direct call to `sell`, it could check both arguments together.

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

The upper bound is excluded. `seats[..2]` covers indices 0 and 1. `seats[1..3]` covers 1 and 2. The function could write index 1 through `dst` and read it through `src` during the same call.

You'll get `E132`, `cannot borrow 'seats' as mutable while also borrowed in the same call`. Both arguments would be fine on their own. It's the overlap at index 1 that matters. Use the same split point for the end of one range and the start of the next.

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

`E130` says `use of 'first' invalidated by mutation of 'seats'`. The index is still zero. A push can move the storage when the vector fills up. Even with spare capacity here, the checker treats the push as invalidating `first`. Take the pointer once you've finished adding elements.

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

Follow the writes in order. First `*first=4` changes the first element. The expected type in `row const []uint=seats` borrows the vector for reading, so `print_u(row[0])` gives `4`. After that read, `as_slice()` lends a writable slice. The final print gives `1`.

If you need the value as it was before a push, copying a number with `first=seats[0]` also works. If you save an index to look it up again, check that it still identifies the item you meant. Removing an earlier element can change that.

## Rules

- Use `const *T` for a read and `*T` when you also need to write. For a sequence, use `const []T` or `[]T`.
- Finish using views before an operation that might invalidate them. Borrow again afterwards if you need the new data.
- Give a call separate fields or adjacent ranges when it needs to write through one of several arguments.

## Summary

You've followed a borrow from one statement to the next. What if the printer reads the name on one branch and the booking changes on another? Next you'll trace the paths the control-flow safety checker considers, including a path back round a loop.
