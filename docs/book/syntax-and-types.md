# Syntax and types

`readings=[18,21,20,17]` gives you an array of four numbers. A function that counts readings should work just as well on the last two, or on a hundred readings from another sensor. The choice of type decides whether you can pass all three to the same function.

## Read a block

Before we count readings, let's give each one a label. Watch for two ways of showing where a block begins and ends.

```qq run playground
const LIMIT=20

status(n uint) str:
 if n<LIMIT: "below"
 elif n==LIMIT: "at"
 else: "above"

main() uses io {
 readings=[18,21,20,17]
 for n in readings {
  puts(status(n))
 }
}
```

*Listing 1.2a. Two ways to write a block*

You'll see `below`, `above`, `at` and `below` in that order. The last expression of `status` is an `if`. Each branch supplies a `str`.

A colon introduces a body. Write a single expression on the same line or indent the following lines. A line back at the previous indentation ends the block. Braces mark both ends explicitly. In the example, `main` and the loop use braces. `qq fmt` uses one space per indentation level by default. Avoid mixing tabs and spaces.

Names start with an ASCII letter or `_` and can include digits after that. Case matters. `LIMIT` is a constant declared at file scope. `if` and `return` are reserved, whilst names such as `move` have a special meaning only in certain positions. See the [keyword list](../../STABILITY.md#reserved-vs-contextual-keywords-stable-v07).

Use `//` for a comment and `///` for a declaration's documentation. A single quote delimits a character such as `'A'` or `'\n'`. Double quotes delimit a string. In `r"\n"` the backslash and `n` are two separate bytes.

## Choose a number type

An unsigned reading works for a room at 20 degrees. A sensor outside in January might disagree. Let's give it a signed reading in tenths of a degree. What result should you expect for `-25`?

```qq test
/// Convert tenths of a degree to degrees.
degrees(tenths int) f64: (tenths as f64)/10.0

test "a reading below zero":
 raw int=-25
 assert(degrees(raw)==-2.5)
 assert(0b1010==0x0a && 0o12==10)
 assert(1_000==1000)
 assert("1_000".len==5)
 assert(r"\n".len==2)
```

*Listing 1.2b. Converting a signed reading to degrees*

Read `degrees(tenths int) f64` from left to right. It takes one `int` named `tenths` and returns an `f64`. The cast `as f64` is explicit because `tenths` already has an integer type. An exactly representable integer literal can take its floating-point type from context.

Notice the prefixes in the next assertion. `0b1010`, `0x0a` and `0o12` write ten in binary, hexadecimal and octal. You can group digits with underscores.

| Bits | Unsigned | Signed | Floating point |
| --- | --- | --- | --- |
| 8 | `byte`, `u8` | `i8` | |
| 16 | `half`, `u16` | `i16` | |
| 32 | `word`, `u32` | `i32` | `f32` |
| 64 | `uint`, `u64`, `usize` | `int`, `i64`, `isize` | `f64` |

An untyped parameter or field defaults to `uint`. In `add(a,b uint)` the type applies to both names. Use `bool` for `true` or `false`. A function that returns no value has result type `void`.

### Read a number from text

What changes when you put quotes around `1_000`? Save Listing 1.2b as `main.qq` and run `qq test main.qq`. Now remove the underscore from both `1_000` and `"1_000"`. Which assertion will fail when you run the test again?

`1_000` and `1000` are the same integer. In a string, `.len` counts bytes. The underscore takes up one byte, so `"1000"` has four bytes where `"1_000"` had five. Put both underscores back and run the test once more.

Suppose a sensor sends those five bytes. Let's compare two functions in `std/str` that turn text into a number. The name after the dot tells `qq doc` which function to show.

```sh
qq doc std/str.parse_u64
qq doc std/str.parse_u64_strict
```

You'll see `uint!badint` in both signatures. Each function returns a `uint` or reports an error called `badint`. Look at the `Documentation` line in each result. `parse_u64` reads `"1_000"` as 1000. `parse_u64_strict` rejects the underscore.

Which would you choose for a sensor that promises to send only digits? We'll [test that choice with a humidity reading](optionals-and-errors.md#name-the-errors-a-caller-can-handle).

## Bind, update and return a pair

Suppose zero means the sensor skipped a reading. We'd like both the number of readings we kept and their sum. Before you run Listing 1.2c, work out the two numbers you expect for `[8,0,4]`.

```qq run playground
totals(xs const []uint) (uint,uint):
 count=0
 sum=0
 for n in xs:
  if n==0: continue
  count++
  sum+=n
 (count,sum)

main() uses io:
 xs=[8,0,4]
 n,total=totals(xs)
 print_u(n)
 print_u(total)
```

*Listing 1.2c. Returning the count and sum together*

`count=0` creates the local. A later `count=0` in the same scope resets it. `++` adds one and `+=` adds the value on the right. Here `continue` skips zero, so the program prints `2` and `12`.

The result is a tuple. `n,total=totals(xs)` evaluates the call once. You could keep the pair in `p` and use `p.0` and `p.1`, or discard the count with `_,total=totals(xs)`.

`for i..n` counts from zero up to, but excluding, `n`. For a different start use `for i in lo..hi`. Write `..=` to include the upper bound. `while` tests its condition before each iteration. `break` leaves the loop. A guard such as `i<n else break` takes the exit when the condition is false.

### Keep the original positions

Suppose you want to mark the readings that reached 20 on a chart. Does the first mark go at position zero or one?

```qq run playground
main() uses io:
 readings=[18,21,20,17,23]
 for i,n in readings if n>=20: print_u(i)
```

*Listing 1.2d. Finding the positions that reached the limit*

The program prints `1`, `2` and `4`. The filter skips the first and fourth readings. It leaves the original indices intact. Both `i` and `n` are read-only. To change a copy, start the loop body with `value=n`.

With a container that supplies an `iter()` method, `for` gets an iterator once and calls its `next()` method until it returns `none`. If the iterator yields pairs, the two loop variables receive the parts of each pair. A map, for example, can give you a key and a value pointer.

### Test for one of several values

We calibrate our sensor at 18 and 20 degrees. To count readings at those two points, we can ask `if n in 18,20:`. What happens if we put that same test inside a call? Save Listing 1.2e as `main.qq` and run `qq check main.qq`.

```qq expect-error: E111
main():
 n=20
 assert(n in 18,20)
```

*Listing 1.2e. Passing two arguments to `assert` by mistake*

```text
main.qq:3:2: error[E111]: 'assert' expects 1 argument(s), got 2
```

We meant to pass one boolean to `assert`. The comma split the call into two arguments, `n in 18` and `20`. Put parentheses around the choices, as in `assert(n in (18,20))`. Now let's try a reading between the two points as well.

```qq test
test "count the two calibration points":
 readings=[18,19,20]
 count=0
 for n in readings:
  if n in 18,20: count++
 assert(count==2)
 assert(readings[2] in (18,20))
 assert(!(readings[1] in (18,20)))
```

*Listing 1.2f. Counting just the calibration points*

Notice the two jobs `in` does here. The loop `for n in readings` visits each element. The condition `if n in 18,20` asks whether that element equals 18 or 20. The last two assertions check 20 and 19. Both are in the array, but only 20 is a calibration point. The `!` in the last assertion reverses the answer.

The membership test takes individual values. If someone hands you an array of calibration points, loop over its elements to look for a match.

Run `qq test main.qq`. Now change just the condition to `if 18<=n<=20:` and test again. Why does `assert(count==2)` fail? The chained comparison includes 19, so the count is three. Restore the membership test to count just the two calibration points.

## Check a calculation before you use it

Suppose a file gives you a count of readings, each two bytes long, after a four-byte header. A wrapped length could make a huge count look like a small file.

```qq test
import std/math

file_size_for(count uint) ?uint:
 body=math.checked_mul_u64(count,2)?
 math.checked_add_u64(body,4)

test "both steps can overflow":
 top uint=0xffff_ffff_ffff_ffff
 assert(top+1==0)
 assert(file_size_for(3)==10)
 assert(file_size_for(top)==none)
 assert(file_size_for(top/2)==none)
```

*Listing 1.2g. Checking both parts of a file length*

Integer `+`, `-` and `*` wrap. The checked functions return `none` on overflow. The `?` on the first call returns `none` from `file_size_for` if the multiplication failed. In the last test the multiplication fits. Adding the header would wrap, so the second check matters.

Integer division and remainder by zero trap. So does indexing outside an array. Those checks stay on in a normal `--release` build. The compiler can leave out a check it proves unnecessary.

### Take a byte from a larger number

Two bytes arrive in one integer. You can isolate the low byte with a mask, then shift right to get the next one.

```qq test
low_byte(n uint) byte: n&0xff

test "two bytes of a reading":
 n uint=0x1234
 assert(low_byte(n)==0x34)
 assert(low_byte(n>>8)==0x12)
```

*Listing 1.2h. Extracting bytes with a mask and a shift*

The mask leaves at most eight bits, so qq accepts the result as a `byte`. A plain `uint` could be too large.

## Start partway through an array

Let's find the position of the highest reading. When two readings tie, keep the first. A caller can ask to start further along the array.

```qq test
peak_from(xs const []uint,start uint=0) uint req start<xs.len ens start<=ret<xs.len:
 best=start
 for i in start+1..xs.len inv start<=best<i:
  if xs[i]>xs[best]: best=i
 best

test "keep the first maximum in the search":
 xs=[9,5,7,7]
 assert(peak_from(xs)==0)
 assert(peak_from(start=1 xs=xs)==2)
```

*Listing 1.2i. Finding the first maximum from a chosen index*

The first call uses the default `start=0`. The second names the arguments and skips the 9. The two sevens tie. Only a larger value changes `best`, so the result is 2. Named arguments bind by name and evaluate in the order you wrote them.

Read the conditions around the loop as three promises.

- `req` gives the caller a precondition. There must be a reading at `start`.
- `inv` gives the loop an invariant. At the start of each iteration, `best` belongs to the part we've searched.
- `ens` gives the function a postcondition. The result `ret` must be an index in the requested range.

A failed check traps. By default, qq checks these conditions at run time unless it proves a check redundant. A normal `--release` build omits loop invariant checks and keeps unproved preconditions and postconditions. If empty input is routine, use an optional result instead of requiring the caller to supply a reading.

### When can you leave out an argument?

Save the `peak_from` example as `peak.qq` and run `qq doc --no-deps peak.qq`. Look for `start = 0` in the signature. Where did `uint` go?

In the declaration, change `start uint=0` to `start=0` and run `qq test peak.qq`. The test passes. The parameter still has its default type, `uint`. What happens if you also remove `=0`?

Leave just `start` in the declaration, as in Listing 1.2i without a default. Save it as `peak.qq` and run `qq check peak.qq`.

```qq expect-error: E111
peak_from(xs const []uint,start) uint req start<xs.len ens start<=ret<xs.len:
 best=start
 for i in start+1..xs.len inv start<=best<i:
  if xs[i]>xs[best]: best=i
 best

test "keep the first maximum in the search":
 xs=[9,5,7,7]
 assert(peak_from(xs)==0)
 assert(peak_from(start=1 xs=xs)==2)
```

*Listing 1.2i (without a default). Omitting a required argument*

```text
peak.qq:9:9: error[E111]: 'peak_from' expects 2 argument(s), got 1
```

The first call relied on the default value. The second already supplies `start=1`. Change `peak_from(xs)` to `peak_from(xs,0)` and run `qq test peak.qq` again. Both assertions pass.

Run `qq doc --no-deps peak.qq` again. Now you'll see just `start`. When you run `qq doc` on [Listing 1.1d](getting-started.md#put-the-rule-in-a-test), `limit` appears the same way. The type is `uint` and the caller supplies the value.

## Arrays own their elements, slices borrow them

Let's return to the four readings from [Getting started](getting-started.md). The sensor read one degree too low for the middle two readings. We'll make a copy of the array, then correct both values through a slice. Which of the two arrays will change?

```qq test
raise_by_one(xs []uint):
 for i..xs.len: xs[i]++

test "the middle pair is a window into the array":
 readings=[18,21,20,17]
 copy=readings
 raise_by_one(readings[1..3])
 assert(readings==[18,22,21,17])
 assert(copy==[18,21,20,17])
 assert(readings?[4]==none)
 assert(readings[..0].len==0)
```

*Listing 1.2j. Changing the array through a slice*

`uint[4]` holds four integers inline. Assigning this array of integers to `copy` copies them. `readings[1..3]` gives `raise_by_one` a slice starting at index 1 and ending just before index 3. The first element of the slice is the second element of the array.

```svg diagram
<svg viewBox="0 0 360 154">
  <title>Slice indices zero and one refer to array indices one and two</title>
  <text class="note" x="14" y="18">readings</text>
  <rect class="node" x="14" y="28" width="74" height="40" rx="5"/>
  <rect class="accent" x="100" y="28" width="74" height="40" rx="5"/>
  <rect class="accent" x="186" y="28" width="74" height="40" rx="5"/>
  <rect class="node" x="272" y="28" width="74" height="40" rx="5"/>
  <text class="label" x="51" y="53" text-anchor="middle">18</text>
  <text class="label" x="137" y="53" text-anchor="middle">21</text>
  <text class="label" x="223" y="53" text-anchor="middle">20</text>
  <text class="label" x="309" y="53" text-anchor="middle">17</text>
  <path class="edge" d="M137 102 V75 M131 81 L137 75 L143 81 M223 102 V75 M217 81 L223 75 L229 81"/>
  <text class="label" x="137" y="122" text-anchor="middle">xs[0]</text>
  <text class="label" x="223" y="122" text-anchor="middle">xs[1]</text>
  <text class="note" x="180" y="146" text-anchor="middle">readings[1..3] before the call</text>
</svg>
```

Read the two arrows from the bottom up. When `raise_by_one` writes to `xs[0]`, it writes to `readings[1]`. On the next trip through the loop, `xs[1]` refers to `readings[2]`. The two assertions compare the arrays element by element. Only the middle pair in `readings` changed.

A slice carries a pointer and a length. `[]uint` permits writes. Use `const []uint` when the function only reads. An array can supply either view if the array itself is writable. You can pass the same data to two read-only parameters.

Let's see what happens when we promise to read the numbers and then try to change one. Save Listing 1.2k as `main.qq` and run `qq check main.qq`.

```qq expect-error: E114
reset(readings const []uint):
 readings[0]=0
```

*Listing 1.2k. Trying to write through a read-only view*

```text
main.qq:2:2: error[E114]: cannot mutate through 'const' pointer or immutable target
```

The assignment is on line 2, but the promise is on line 1. `const` tells the caller we'll leave the readings alone. To reset a reading, ask the caller for a writable slice. We also need to decide what to do when the slice is empty.

```qq test
reset(readings []uint):
 if readings.len>0: readings[0]=0

test "only the first reading changes":
 x=[18,21]
 reset(x[..0])
 assert(x[0]==18)
 reset(x[..])
 assert(x[0]==0 && x[1]==21)
```

*Listing 1.2l. Asking for a writable slice*

Run `qq test main.qq`. The first call passes a slice of length zero, so the guard skips the assignment. The second call passes both elements. This time the first element changes and the second stays put.

For a single element, `*uint` points to writable storage and `const *uint` lets you read it. `&x` takes the address of `x` and `*p` reads through `p`. A slice carries the length you need to check an index. A pointer to one element doesn't.

## Text and bytes

The built-in type is `bytes`, in lower case. It's a writable byte slice. The name `Bytes` would need its own declaration. A `str` gives a read-only view. Its length and indices count bytes. That's worth checking before you use them to count letters.

```qq test
stamp(dst bytes):
 if dst.len>0: dst[0]='A'

starts_with_a(s const []byte) bool: s?[0]=='A'

test "a byte offset is not a character count":
 raw byte[2]=[0,0]
 stamp(raw[..])
 assert(starts_with_a(raw[..]))
 assert(!starts_with_a(""))
 assert("é".len==2 && "é"[0]==0xc3)
```

*Listing 1.2m. Reading and changing bytes*

Use `s?[i]` when an index might be missing. It yields `?byte` here, so an empty input simply fails the comparison with `'A'`. `str` and `const []byte` can supply one another. Neither gives the caller permission to change the bytes.

When the text grows, keep the storage in a `Buf`. A formatted string uses `alloc` and produces a buffer. Give the receiving variable a `str` type to borrow its contents.

```qq run
main() uses alloc io:
 n=20
 line=f"limit {n:04d}"
 view str=line
 puts(view)
```

*Listing 1.2n. Borrowing a formatted line*

The output is `limit 0020`. Finish using `view` before you change `line`. Without the `str` annotation, `view=line` would move the buffer. For a growing sequence of other types use `Vec<T>`. Writing `xs Vec<uint>=[1,2]` selects a vector and needs `alloc` for its storage. Without that type, `xs=[1,2]` makes a fixed array.

## How big is an optional?

A compiler can sometimes store `none` in an unused bit pattern of the payload. This is called niche packing. Don't budget for it in qq. Ask the compiler about the types you actually store.

```qq run
size_of<T>() uint: T.size

main() uses io:
 print_u(size_of<*byte>())
 print_u(size_of<?*byte>())
 print_u(size_of<?str>())
```

*Listing 1.2o. Measuring optional values*

With qq 0.8.21 on 64-bit Linux this prints `8`, `16` and `24`. Even the optional pointer takes more space than its payload. These are layout observations for this compiler. Choose an explicit byte format for data you save to disk.

## Rules

- Use an array when you know the number of elements. Pass a slice when the length can vary.
- Use `const []T` for reading and `[]T` when changes should reach the caller.
- Use `n in (18,20)` for a choice of values and `18<=n<=20` for the whole interval.
- Check arithmetic that determines a length. Use `?[i]` if a missing element is an ordinary result.

## Summary

You've seen how the [type of a value](../../SPEC.md#types) determines what you can do with it. A slice let us change part of an array without making another copy. But when two sensors report 20 degrees, an array of numbers won't tell us which sensor sent which reading. Next we'll [give each reading a name](structs-enums-interfaces.md).
