# Structs, enums and interfaces

We've counted readings without keeping track of where they came from. Now two sensors send the same number. One's in the kitchen and one's outside. Let's keep each reading with the name of its sensor.

## Give each field a name

The kitchen sensor reads two degrees too low. We'll keep the original reading and correct a copy. Before running the test, look at the call to `adjust`. Which fields do you expect the two readings to have in common?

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

Let's follow `corrected.adjust(2)` through the test.

1. At `corrected=original`, both readings contain 19 and both `str` views refer to the same text.
2. `adjust` adds 2 to `degrees` in `corrected`. The first assertion checks that `original` still holds 19.
3. `corrected.above(20)` compares 21 with 20. It returns `true`. The last assertion checks that both readings still name the same room.

Here the integer and the view can both be copied. A record that owns a buffer moves when you assign it to another variable.

Write a method at the left margin, outside the struct. In `Reading.adjust`, `degrees` refers to the receiver's field. You can write `self.degrees` to make that explicit. The receiver `self` is a pointer to the record. You can change its fields, but you can't rebind `self`.

### Share a type across files

Our sensor keeps the latest correction and counts how many corrections we've recorded. We'd like to share the correction and keep the count private. Let's see what happens when we move a test from one file to another.

In an empty directory, save Listing 1.3b as `sensor.qq`.

```qq test
pkg struct Calibration:
 pkg offset int
 _samples uint

pkg Calibration.record(delta int):
 offset=delta
 _samples++

pkg factory() Calibration: Calibration{}

test "record a correction":
 c=factory()
 c.record(-2)
 assert(c.offset==-2)
 assert(c._samples==1)
```

*Listing 1.3b. Sharing a calibration within one package*

Run `qq test sensor.qq`. Both assertions pass. The call to `record` sets `offset` to -2 and raises `_samples` from zero to one.

Now move just the test into a new file called `main.qq` in the same directory. Change `c=factory()` to `c=sensor.factory()`. The name `sensor` comes from the filename `sensor.qq`.

Run `qq check main.qq`. You'll see `error[E113]: '_samples' is private to module 'sensor'`. Why can we still read `offset` on the line above it?

A top-level declaration is public by default. `pkg` restricts it to your package. Both files belong to the same package, so the test can call `factory` and `record` and read `offset`. The leading underscore keeps `_samples` private to `sensor.qq`, even if the caller knows the field's position.

Remove the last assertion and run `qq test main.qq`. The test passes again. If you want to check the count too, keep a test for it in `sensor.qq`.

A leading underscore also makes a top-level helper private to its file. The [visibility rules](../../SPEC.md#modules-and-visibility) explain how qq finds a package boundary.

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

Notice where the compiler points. The `match` starts on line 6. Its only arm gives us a string for a sample. What should `label` return for `.offline`? Let's give that case an arm of its own. While we're here, we can use the sample to distinguish frost from warmer weather.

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

The program prints `frost`, `reading` and `offline`. Follow `-2` through the first call. The expression `.sample(-2)` puts the number into a `Report`. The pattern `.sample(n)` gives that number a name inside the arm. We call the number the variant's *payload*. Since `n<0`, the arm gives us `"frost"`. The `.offline` variant carries no payload.

The parameter `r Report` tells qq which enum `.sample` belongs to. You can also spell out `Report.sample(-2)` to make the choice clear.

Both statement and expression matches have to cover the enum. A `_` arm takes whatever's left. Naming each variant makes the compiler point out the places to revisit when you add a case. Outside the defining module, an enum marked `@non_exhaustive` requires `_` even if you've listed all the variants you know.

### Match more than one field

A forecast gives us either a steady temperature or a low and a high. How far apart are the temperatures? Before you run the test, work out which number will reach `a`.

```qq test
enum Forecast:
 steady(int)
 range(low,high int)

spread(f Forecast) int:
 match f:
  .steady(_): 0
  .range(a,b): b-a

test "how far apart are the two temperatures":
 assert(spread(.range(high=7,low=-2))==9)
 assert(spread(.steady(7))==0)
```

*Listing 1.3e. Matching a forecast with two temperatures*

Save Listing 1.3e as `main.qq` and run `qq test main.qq`. The pattern `.range(a,b)` follows the declaration, so `a` gets `-2` and `b` gets `7`. Swap the two named arguments in the call and run the test again. The difference is still 9.

Now change just the match arm to `.range(high,low): high-low`. Run `qq test -t interp main.qq`. The interpreter points to the first assertion. We used the same names as the declaration. What went wrong?

Run `qq doc --no-deps main.qq` and look for `range(low, high int)`. The first field is the low temperature. In the pattern we gave that value the local name `high`. So `high-low` computes `-2 - 7`, which gives us `-9`.

Change the arm to `.range(low,high): high-low` and run the test again. Now the names agree with the field order and the test passes.

Try `qq doc --compact main.qq` too. A compiler built from the current source shows both fields. On the published v0.8.21 SDK the compact entry stops at `enum Forecast`. The `--no-deps` command above shows the fields on both versions.

In `.steady(_)`, the underscore ignores the temperature. We already know the difference is zero. If you only need the low in a `.range` arm, write `.range(a,_)`. Compare that with a whole `_` arm, which accepts any remaining variant.

### Give a plain enum a method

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

*Listing 1.3f. Giving a plain enum a method*

Remember that `self` is a pointer. The expression `*self` gives the `match` the unit itself. Try adding a third unit. Which method do you need to change?

### Match a range of numbers

A new sensor sends a status byte. The manual says codes 0 to 2 mean it's ready, and 7 or 9 mean you should try again. How should you treat 8?

```qq test
status(code byte) str:
 match code:
  0..=2: "ready"
  7|9: "retry"
  _: "unknown"

test "read a status byte":
 assert(status(0) == "ready" && status(2) == "ready")
 assert(status(3) == "unknown")
 assert(status(7) == "retry" && status(9) == "retry")
 assert(status(8) == "unknown")
```

*Listing 1.3g. Distinguishing a range from a choice of codes*

`0..=2` includes both ends. Remember the [two calibration points](syntax-and-types.md#test-for-one-of-several-values)? The pattern `7|9` makes the same choice as `if code in 7,9:`. The gap between those two numbers falls through to `_`. Try changing `7|9` to `7..=9`. The last assertion catches the difference.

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

*Listing 1.3h. Sending the same readings to two destinations*

Start with the first call to `replay`. Each time around the loop, `Display.accept` replaces `last`. The final value is 17. In the second call, `Counter.accept` leaves `total` alone for 18 and 17, and increments it for 21 and 20. That's how the same loop can give us 17 on the display and 2 on the counter.

`iface Sink` lists a method and its signature. Both records already have that method. Neither needs to name the interface in its declaration. This is called structural typing.

At each call, `&` supplies a pointer to the actual destination. The interface value pairs the data pointer with a method table. The call `out.accept(n)` uses that table to pick the method at run time. The changes land in `screen` or `hits`, which is why you can read them after `replay` returns.

An implementation must fit the interface's declared effects too. If `Display.accept` starts printing, the interface and its callers need to allow output. We'll see how to check that shortly.

### Does the counter have to print?

Let's watch each reading arrive. We changed only `Display.accept` from Listing 1.3h. Save this version as `main.qq` and run `qq check main.qq`.

```qq expect-error: E116
iface Sink:
 accept(n int)

struct Display: last int
Display.accept(n int) uses io:
 last=n
 print_i(n)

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

*Listing 1.3h (with output). Passing a display that needs `io`*

```text
main.qq:20:18: error[E116]: method 'Display.accept' performs effect(s) 'io' not declared on 'Sink'
main.qq:7:2: note: calling builtin 'print_i' requires io
```

Follow the two locations. The error points to the call where we pass `&screen` as a `Sink`. The note points to the new call to `print_i`. The interface still promises that callers can use `accept` without allowing output.

Under `iface Sink`, change the declaration to `accept(n int) uses io` and check again. This time you get `error[E105]: function 'replay' performs undeclared effect(s): io`. The call to `out.accept(n)` can now print.

What if we pass only the counter? Put `//` before `replay(readings,&screen)` and run `qq check main.qq` again. You still get `E105`. The compiler checks the body of `replay` using the type of `out`. Any `Sink` can arrive here.

Restore the call and add `uses io` just before the colon in the declaration of `replay`. Leave `Counter.accept` alone. Run `qq test main.qq` again. Both assertions pass. The interface allows a destination to print. The counter can still just count.

We'll [follow an effect through a call](effects-and-capabilities.md#follow-an-effect-through-a-call) again when we look at helper functions.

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

*Listing 1.3i. Using one range type with signed and unsigned values*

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

*Listing 1.3j. Selecting integer fields at compile time*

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

*Listing 1.3k. Counting variants without a payload*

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

*Listing 1.3l. Checking the offset of a packed field*

A `packed struct` puts fields together without the usual padding. Here the count begins at offset 1 and the whole record needs only byte alignment. It doesn't choose the byte order for a file format. Use `T.type_id` to compare type identities within one compilation. For example, `word.type_id==u32.type_id` because both names mean the same type. Don't write it into a file as a permanent tag.

### Give a caller a useful error

A count should be an integer. A floating-point type also has a size, so reading `T.size` alone won't catch a mistake. Let's write down the rule in the function and try to break it. Run `qq check main.qq` on Listing 1.3m.

```qq expect-error: E116
count_width<T>() uint:
 if !T.is_int: comptime_error("expected an integer count")
 T.size

main() uses io: print_u(count_width<f64>())
```

*Listing 1.3m. Passing a floating-point type for a count*

```text
main.qq:5:25: error[E116]: expected an integer count
```

The message comes from line 2, but the compiler points to line 5. That's where we asked it to use `f64` for `T`. For that type, `T.is_int` is false and the compiler reaches `comptime_error`.

Change just the type argument to `word`.

```qq run playground
count_width<T>() uint:
 if !T.is_int: comptime_error("expected an integer count")
 T.size

main() uses io: print_u(count_width<word>())
```

*Listing 1.3n. Asking for the width of an integer count*

Run this version. The compiler leaves out the error branch and the program prints `4`. Try `byte` next. What will it print?

## Rules

- Give related values fields in a struct. Put operations on those fields in methods.
- Use an enum for alternatives. Cover each case in a `match` and bind payload fields in declaration order.
- Use an interface when the caller supplies a value with the methods you need. Use a generic when the code needs to know the concrete type.
- Check a restriction on a type where you can explain it to the caller.

## Summary

You can now keep a reading with its sensor, handle an offline sensor and send one set of readings to two destinations. Sometimes all you need to know is whether a reading arrived. Next we'll [tell absence from an error](optionals-and-errors.md).
