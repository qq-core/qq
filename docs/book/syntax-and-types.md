# Syntax and types

`readings=[18,21,20,17]` gives you an array of four numbers. A function that counts readings should work just as well on the last two, or on a hundred readings from another sensor. The choice of type decides whether you can pass all three to the same function.

## Read a block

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

An unsigned reading works for a room at 20 degrees. A sensor outside in January might disagree.

```qq test
/// Convert tenths of a degree to degrees.
degrees(tenths int) f64: (tenths as f64)/10.0

test "a reading below zero":
 raw int=-25
 assert(degrees(raw)==-2.5)
 assert(0b1010==0x0a && 0o12==10)
 assert(1_000==1000 && r"\n".len==2)
```

*Listing 1.2b. Converting a signed reading to degrees*

Read `degrees(tenths int) f64` from left to right. It takes one `int` named `tenths` and returns an `f64`. The cast `as f64` is explicit because `tenths` already has an integer type. An exactly representable integer literal can take its floating-point type from context.

| Bits | Unsigned | Signed | Floating point |
| --- | --- | --- | --- |
| 8 | `byte`, `u8` | `i8` | |
| 16 | `half`, `u16` | `i16` | |
| 32 | `word`, `u32` | `i32` | `f32` |
| 64 | `uint`, `u64`, `usize` | `int`, `i64`, `isize` | `f64` |

An untyped parameter or field defaults to `uint`. In `add(a,b uint)` the type applies to both names. Use `bool` for `true` or `false`. A function that returns no value has result type `void`.

## Bind, update and return a pair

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

*Listing 1.2d. Checking both parts of a file length*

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
 assert(low_byte(n) in (0x12,0x34))
```

*Listing 1.2e. Extracting bytes with a mask and a shift*

The mask leaves at most eight bits, so qq accepts the result as a `byte`. A plain `uint` could be too large. The last line checks membership in a list of values. The parentheses keep the commas inside the argument to `assert`.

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

*Listing 1.2f. Finding the first maximum from a chosen index*

The first call uses the default `start=0`. The second names the arguments and skips the 9. The two sevens tie. Only a larger value changes `best`, so the result is 2. Named arguments bind by name and evaluate in the order you wrote them.

Read the conditions around the loop as three promises.

- `req` gives the caller a precondition. There must be a reading at `start`.
- `inv` gives the loop an invariant. At the start of each iteration, `best` belongs to the part we've searched.
- `ens` gives the function a postcondition. The result `ret` must be an index in the requested range.

A failed check traps. By default, qq checks these conditions at run time unless it proves a check redundant. A normal `--release` build omits loop invariant checks and keeps unproved preconditions and postconditions. If empty input is routine, use an optional result instead of requiring the caller to supply a reading.

## Arrays own their elements, slices borrow them

```qq test
raise_first(xs []uint):
 if xs.len>0: xs[0]++

test "the middle pair is a window into the array":
 readings=[18,21,20,17]
 copy=readings
 raise_first(readings[1..3])
 assert(readings[1]==22 && copy[1]==21)
 assert(readings?[4]==none)
 assert(readings[..0].len==0)
```

*Listing 1.2g. Changing the array through a slice*

`uint[4]` holds four integers inline. Assigning this array of integers to `copy` copies them. `readings[1..3]` gives `raise_first` a slice starting at index 1 and ending just before index 3. The first element of the slice is the second element of the array.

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

A slice carries a pointer and a length. `[]uint` permits writes. Use `const []uint` when the function only reads. An array can supply either view if the array itself is writable. You can pass the same data to two read-only parameters.

Try writing through the read-only view. `qq check` reports `E114` on the assignment.

```qq expect-error: E114
reset(readings const []uint):
 readings[0]=0
```

*Listing 1.2h. Trying to write through a read-only view*

```text
main.qq:2:2: error[E114]: cannot mutate through 'const' pointer or immutable target
```

The problem is in the promise we made to the caller. If we really intend to reset a reading, ask for a writable slice. Whilst we're here, handle an empty slice too.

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

*Listing 1.2i. Asking for a writable slice*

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

*Listing 1.2j. Reading and changing bytes*

Use `s?[i]` when an index might be missing. It yields `?byte` here, so an empty input simply fails the comparison with `'A'`. `str` and `const []byte` can supply one another. Neither gives the caller permission to change the bytes.

When the text grows, keep the storage in a `Buf`. A formatted string uses `alloc` and produces a buffer. Give the receiving variable a `str` type to borrow its contents.

```qq run
main() uses alloc io:
 n=20
 line=f"limit {n:04d}"
 view str=line
 puts(view)
```

*Listing 1.2k. Borrowing a formatted line*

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

*Listing 1.2l. Measuring optional values*

With qq 0.8.21 on 64-bit Linux this prints `8`, `16` and `24`. Even the optional pointer takes more space than its payload. These are layout observations for this compiler. Choose an explicit byte format for data you save to disk.

## Summary

- Use an array when you know the number of elements. Pass a slice when the length can vary.
- Use `const []T` for reading and `[]T` when changes should reach the caller.
- Check arithmetic that determines a length. Use `?[i]` if a missing element is an ordinary result.

So far we've passed one array around. Next we'll [keep a value and a sensor name together](structs-enums-interfaces.md). The [type reference](../../SPEC.md#types) covers both individual values and the types you can build from them.
