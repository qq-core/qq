# Structs, enums and interfaces

We've counted readings without keeping track of where they came from. Now two sensors send the same number. One's in the kitchen and one's outside. Let's keep each reading with the name of its sensor.

## Give each field a name

```qq test
struct Reading:
 room str
 degrees int

Reading.adjust(delta int):
 degrees+=delta

Reading.above(limit int) bool: degrees>limit

test "correct the copy":
 room="kitchen"
 degrees int=19
 original=Reading{=room degrees}
 corrected=original
 corrected.adjust(2)
 assert(original==Reading{"kitchen",19})
 assert(corrected.above(20))
 assert(corrected.room==original.room)
```

*Listing 1.3a. Correcting a copy of a reading*

`Reading{"kitchen",19}` supplies fields in declaration order. `Reading{room="kitchen" degrees=19}` names the fields. If you already have variables with those names, `Reading{=room degrees}` takes the values from them. Notice the leading `=`. Without it, the two values go into the fields in order, whatever the variables happen to be called.

In this record the integer copies and the two `str` views refer to the same text. Changing the copy's `degrees` leaves the original alone. Copying a record of numbers is different from moving a record that owns a buffer.

Write a method at the left margin, outside the struct. In `Reading.adjust`, `degrees` refers to the receiver's field. You can write `self.degrees` to make that explicit. The receiver `self` is a pointer to the record. You can change its fields, but you can't rebind `self`.

### Share a type across files

Suppose you save the following as `sensor.qq`.

```qq check
pkg struct Calibration:
 pkg offset int
 _samples uint

pkg Calibration.record(delta int):
 offset=delta
 _samples++

pkg factory() Calibration: Calibration{}
```

*Listing 1.3b. Sharing a calibration within one package*

A top-level declaration is public by default. `pkg` restricts it to your package. In another file in that package, `c=sensor.factory()` gives you a calibration. You can call `c.record(-2)` and read `c.offset`. The leading underscore keeps `_samples` inside `sensor.qq`, even if the caller knows the field's position.

Use a file-private field when callers should go through a method. An underscore also makes a top-level helper private to its file. The [visibility rules](../../SPEC.md#core-design-principles) explain how qq finds a package boundary.

## Choose one state with an enum

What if a sensor goes offline? We could add a boolean and ask everyone to ignore `degrees` when it's set. Instead, let the reading exist only in the case where we have one.

```qq expect-error: E116
enum Report:
 sample(int)
 offline

label(r Report) str:
 match r:
  .sample(n): "reading"
```

*Listing 1.3c. Forgetting the offline case*

```text
main.qq:6:8: error[E116]: non-exhaustive match on enum 'Report' (cover all variants or add '_')
```

`label` promises a string for every `Report`. What should it return for `.offline`? Add an arm for that case. Whilst we're here, use the number to distinguish frost from warmer weather.

```qq run playground
enum Report:
 sample(int)
 offline

label(r Report) str:
 match r:
  .sample(n): if n<0: "frost" else: "reading"
  .offline: "offline"

main() uses io:
 puts(label(.sample(-2)))
 puts(label(.sample(0)))
 puts(label(Report.offline))
```

*Listing 1.3d. Handling both sensor states*

The program prints `frost`, `reading` and `offline`. In the first arm, `n` is the `int` carried by `sample`. The second arm has no number to bind. The parameter type tells qq which enum `.sample` belongs to. Write the full name when there's no expected type to guide it.

Both statement and expression matches have to cover the enum. A `_` arm takes whatever's left. Naming each variant makes the compiler point out the places to revisit when you add a case. Outside the defining module, an enum marked `@non_exhaustive` requires `_` even if you've listed all the variants you know.

An enum whose variants carry no data is a plain enum. It works well for a choice of units.

```qq test
enum Unit: celsius, fahrenheit

Unit.symbol() str:
 match *self:
  .celsius: "C"
  .fahrenheit: "F"

test "the unit supplies its own label":
 u Unit=.celsius
 assert(u.symbol()=="C")
```

*Listing 1.3e. Giving a plain enum a method*

## Give two types the same job

A display wants the most recent reading. A counter wants the number of readings at or above a limit. The loop only needs one operation from either of them.

```qq test
iface Sink:
 accept(n int)

struct Display: last int
Display.accept(n int): last=n

struct Counter: limit int, total uint
Counter.accept(n int):
 if n>=limit: total++

replay(xs const []int,out Sink):
 for n in xs: out.accept(n)

test "one loop, two destinations":
 readings int[4]=[18,21,20,17]
 screen=Display{}
 hits=Counter{limit=20}
 replay(readings,&screen)
 replay(readings,&hits)
 assert(screen.last==17)
 assert(hits.total==2)
```

*Listing 1.3f. Sending the same readings to two destinations*

`iface Sink` lists a method and its signature. Both records already have that method. Neither needs to name the interface in its declaration. This is called structural typing.

At each call, `&` supplies a pointer to the actual destination. The interface value pairs the data pointer with a method table. The call `out.accept(n)` uses that table to pick the method at run time. The changes land in `screen` or `hits`, which is why you can read them after `replay` returns.

An implementation must fit the interface's declared effects too. If `Display.accept` starts printing, the interface and its callers need to allow output. We'll see how to check that shortly.

## Leave the type to the caller

Now we'd like a range that works with temperatures and with counts. The comparison stays the same. The type of its operands changes.

```qq test
struct Range<T>: low,high T

Range<T>.includes(x T) bool: low<=x<=high

span<T>(a,b T) Range<T>: Range<T>{a,b}

test "the ends are included":
 air=span<int>(-10,30)
 load=span<uint>(0,100)
 assert(air.includes(-10) && air.includes(30))
 assert(!load.includes(101))
 assert(span(2,4).includes(3))
```

*Listing 1.3g. Using one range type with signed and unsigned values*

`T` is a type parameter. In `span<int>` it stands for `int` all the way through the parameters and the returned record. In the last call qq infers it. The compiler specialises generic code for the concrete types you use. If the type doesn't support ordering, you can't use this `includes` method with it.

Use a generic when the caller knows the type and the same code works for each choice. Use an interface when a function should call a particular set of methods through a value supplied at run time.

## Inspect a type at compile time

Imagine exporting just the integer measurements from a record. If you add a humidity field tomorrow, you'd like it to turn up automatically.

```qq run
struct Snapshot:
 room str
 degrees int
 humidity uint

columns<T>(row T) uses io:
 for f in T.fields if f.type.is_int:
  puts(f.name)
  if f.type.is_signed: print_i(f.get(row))
  else: print_u(f.get(row))

main() uses io:
 columns(Snapshot{"kitchen",19,60})
```

*Listing 1.3h. Selecting integer fields at compile time*

You'll see `degrees`, `19`, `humidity` and `60`. The compiler expands the field loop in declaration order. The filter leaves out `room`. For each remaining field, `f.get(row)` reads the corresponding value. The type test keeps the signed print call for `degrees` and the unsigned one for `humidity`.

`T.fields` also exposes each field's index, size and offset. You can use `f.type` as another generic argument. For an enum, iterate over `T.variants` instead.

```qq test
enum Report:
 sample(int)
 offline

empty_cases<T>() uint:
 count=0
 for v in T.variants if v.field_count==0:
  count++
 count

test "only offline needs no argument":
 assert(Report.variant_count==2)
 assert(empty_cases<Report>()==1)
```

*Listing 1.3i. Counting variants without a payload*

A variant has an index, a name and a field count. You can use `v.value` to construct a variant with no payload. Filter first as we did here. A `sample` still needs an integer.

### Check a layout

Use `T.size` and `T.align` to inspect a layout. Suppose an external format puts a four-byte count straight after a channel number.

```qq test
packed struct Header: channel byte, count word

test "the count follows the channel":
 assert(Header.size==5 && Header.align==1)
 for f in Header.fields if f.name=="count":
  assert(f.offset==1)
```

*Listing 1.3j. Checking the offset of a packed field*

A `packed struct` puts fields together without the usual padding. Here the count begins at offset 1 and the whole record needs only byte alignment. It doesn't choose the byte order for a file format. Use `T.type_id` to compare type identities within one compilation. For example, `word.type_id==u32.type_id` because both names mean the same type. Don't write it into a file as a permanent tag.

You can also stop a generic call with an explanation when a type is unsuitable.

```qq test
count_width<T>() uint:
 if !T.is_int: comptime_error("expected an integer count")
 T.size

test "four bytes per count":
 assert(count_width<word>()==4)
```

*Listing 1.3k. Requiring an integer type*

Try changing `word` to `f64`. The branch containing `comptime_error` now applies. The compiler reports `E116` with your message, `expected an integer count`, at the call. Change it back to `word` and the branch goes away.

## Summary

A struct keeps fields together. An enum tells you which case you have. A complete `match` gives each case a result. A generic keeps the concrete type available to the compiler, whilst an interface lets the value choose the method.

A missing reading comes up often enough that qq already has a type for it. Next we'll [tell absence from an error](optionals-and-errors.md).
