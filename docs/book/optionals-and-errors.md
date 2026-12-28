# Optionals and errors

A humidity sensor can report 0%. It can also send an empty packet or send the text `"wet"`. Using zero for all three would make a broken sensor look like a very dry room.

Use `?T` when a value can be absent. Write `R!E` when a successful call gives you `R` and the caller needs to know which error in `E` occurred on failure. Sometimes you need both.

## Keep zero

Our sensor sends one reading per byte. `samples?[0]` asks for it without assuming there's a byte to read.

```qq run playground
first(samples const []byte) ?byte: samples?[0]

main() uses io:
 samples byte[2] = [0, 80]
 if n = first(samples): print_u(n)
 print_u(first(samples[..0]) ?? 50)
```

*Listing 1.4a. Keeping zero distinct from a missing reading*

This prints `0` and then `50`. The first call returns a present `byte`, so `if n = ...` runs even though the value is zero. The second call gets an empty slice. It returns `none`, so `??` supplies the display default.

Use `value == none` to test for absence. Use `value ?? 50` to get a number and leave the optional alone. Use `value ??= 50` to fill an empty slot. Both defaults run only when the value is absent.

## Return early when a reading is missing

Our sensor reads one percentage point too low. We want to add one to each reading we receive. If the packet is empty, we still want the display to show 50. Should we add one to the default too?

A `let` guard gives the reading a name and asks us to say how we'll leave if it's missing. Save this first attempt as `main.qq` and run `qq check main.qq`.

```qq expect-error: E018
corrected(raw ?uint) uint:
 let n = raw else: 50
 n + 1
```

*Listing 1.4b. Giving a guard a value when it needs an exit*

```text
main.qq:2:20: error[E018]: the 'else' block of a 'let' binding must exit
```

The compiler points to `50`. If `raw` is `none`, we have no number to bind to `n`. The `else` block has to leave before we reach `n + 1`. Let's return the default right there.

```qq test
corrected(raw ?uint) uint:
 let n = raw else: return 50
 n + 1

test "correct only readings we received":
 assert(corrected(0) == 1)
 assert(corrected(none) == 50)
```

*Listing 1.4c. Correcting only the readings that arrived*

Run `qq test main.qq`. In the first call the guard binds `n` to zero and we reach `n + 1`. In the second, `return 50` leaves `corrected` before the addition.

Try replacing the `let` line with `n = raw ?? 50`. Which assertion fails now? The default goes through the addition too, so the second call returns 51. Restore the guard and run the test again.

Use `if n = raw:` when you need `n` only inside the branch. The `let` guard introduces a new binding for the rest of the block. For an ordinary local, write `n = 50`.

You may also see `n = raw else return 50`. Here `n` is new, so this gives the same result. Notice where the colon goes. With `let`, write `else: return 50`.

## Pass absence on or give it a name

To average two bytes, fetch each one separately. Widen them to `uint` before adding. Integer division drops any fraction.

```qq test
average(samples const []byte) ?uint:
 a = samples?[0]?
 b = samples?[1]?
 (a as uint + b as uint) / 2

required(samples const []byte) uint!short:
 average(samples) else short

test "a pair gives the same answer either way":
 samples byte[2] = [0, 80]
 assert(average(samples) == 40)
 assert(required(samples)? == 40)

test "a short packet":
 samples byte[1] = [0]
 assert(average(samples) == none)
 _ = required(samples) catch short: return
 assert(false)
```

*Listing 1.4d. Handling a missing sample in two ways*

In `samples?[1]?`, the first question mark belongs to the index. The last one unwraps the result. If the byte is missing, `average` returns `none` straight away. Otherwise the final expression supplies a `uint` and qq wraps it as a present value.

`required` has a stricter rule. It needs both samples. The guard `average(samples) else short` unwraps the average or runs `fail short`. The `!short` in the signature tells callers to handle that error.

In the second test, `catch short: return` ends the test successfully on that error. If the decoder accepts a short packet, execution reaches `assert(false)`. A bare `?` on a missing optional inside a test also fails the test.

## Two kinds of absence

Suppose we look up a packet by its sequence number. We can fail to find the packet, or find it and discover it has no reading. A second optional layer keeps the two cases separate.

```qq test
test "a packet can arrive without a reading":
 field ?uint = none
 found ? ?uint = field
 missing ? ?uint = none
 assert(found != none)
 assert(found? == none)
 assert(missing == none)
 missing ??= 7
 assert(missing? == 7)
 found ??= 7
 assert(found? == none)
```

*Listing 1.4e. Distinguishing a missing packet from a missing field*

Assigning `field` to `found` adds a present outer layer. Comparing with `none` checks just that layer. The test unwraps it with `found?` to check the inner value. The space between the two question marks in `? ?uint` keeps them separate.

Look at the last four lines. A default of 7 fills `missing`. Why doesn't it fill `found`? The assignment `??=` only looks at the outer layer. We found a packet, so that layer is already present. Its field stays empty.

## Name the errors a caller can handle

Now suppose the sensor sends decimal text. The display knows that `255` means the sensor is offline. We'd like the parser to keep the actual number when it rejects a value over 100. Follow `"255"` through the two functions in Listing 1.4f.

```qq test
import std/str

type Reading = badint|high(uint)

humidity(s str) uint!Reading:
 n = str.parse_u64_strict(s)?
 if n > 100: fail high(n)
 n

display(s str) str:
 n = humidity(s) catch {
  badint: return "check the digits"
  high(value): return if value == 255: "sensor offline" else: "out of range"
 }
 if n == 0: "dry" else: "ok"

test "the display recognises the offline code":
 assert(display("100") == "ok")
 assert(display("0") == "dry")
 assert(display("1_0") == "check the digits")
 assert(display("101") == "out of range")
 assert(display("255") == "sensor offline")
```

*Listing 1.4f. Keeping the number that was out of range*

`uint!Reading` means the function returns a `uint` or fails with an error in `Reading`. The alias names two tags. `badint` carries no value. `high(uint)` carries the number.

1. The digits in `"255"` make a perfectly good integer. The parser succeeds, so `n` in `humidity` is 255.
2. Humidity can't exceed 100. The statement `fail high(n)` sends the number back inside the error.
3. In `display`, the arm `high(value)` gives the number a name again. The comparison with 255 succeeds, so you see `"sensor offline"`.

Try tracing `"101"` and `"0"` the same way. Only one of them reaches the last line of `display`.

`str.parse_u64_strict` accepts decimal digits and rejects an empty string, separators and overflow. The `?` after that call passes `badint` to the caller. Notice where we handle `high`. The display knows what 255 means, so it can interpret the number before the test sees the result.

Save this example as `humidity.qq`. Change `n > 100` to `n >= 100` and run `qq test humidity.qq`. Which assertion catches the change? The first one does. A reading of exactly 100 is valid. Restore `>` and try again.

Now run `qq sigs --no-deps --json humidity.qq`. Look for `"err_payloads":{"high":"uint"}`. The [stability guide](../../STABILITY.md) covers the evolving payload format.

What if we call `humidity` directly from the test? Add `assert(humidity("100")? == 100)` as the last line of the test. Run `qq check humidity.qq`, then `qq test humidity.qq`. Both pass with a compiler built from the current source.

With the published v0.8.21 SDK, the check passes, but `qq test` reports `qq: typed error payloads are not yet supported in codegen/run`. Why does a valid reading cause trouble? Before the test can run, the compiler has to handle the case where `?` passes `high(uint)` out of the test. Remove the extra assertion and try again. Now `display` handles `high` and the test passes on both versions.

## Declare and propagate separately

A return type lists the errors a function can report. You still choose what to do at each call. Try checking this file.

```qq expect-error: E112
import std/str

reading(s str) uint!badint:
 str.parse_u64_strict(s)
```

*Listing 1.4g. Leaving a parser error unhandled*

```text
main.qq:4:2: error[E112]: unhandled error(s) 'badint': propagate with '?' or handle with 'catch'
```

You might expect `!badint` on line 3 to be enough. It tells readers which errors can come out of `reading`. The compiler still needs to know what to do if the call on line 4 fails. Should we handle `badint` here or let the caller handle it?

Let's pass it on. Add `?` to the call and give the caller a test for each outcome.

```qq test
import std/str

reading(s str) uint!badint:
 str.parse_u64_strict(s)?

test "the caller gets the error":
 assert(reading("23")? == 23)
 _ = reading("wet") catch badint: return
 assert(false)
```

*Listing 1.4h. Forwarding the parser error*

Run `qq test main.qq`. With `"23"`, both question marks unwrap a successful result. With `"wet"`, `reading` passes `badint` back to the test. The `catch` ends the test there. If we accidentally returned a number for `"wet"`, the test would reach `assert(false)`.

To infer the error set, keep the `?` on the call and change the header to `!reading(s str) uint:`. Save it as `reading.qq` and run `qq sigs --layout --no-deps --json reading.qq`. The checked signature includes `"errs":["badint"]`.

If the caller treats an invalid number as missing, return `none` from the enclosing function.

```qq test
import std/str

number(s str) ?uint:
 str.parse_u64_strict(s) catch return none

test "invalid text counts as absence":
 assert(number("bogus") == none)
 assert(number("0") == 0)
```

*Listing 1.4i. Treating invalid input as a missing value*

`catch return none` exits `number` if parsing fails. On success the parser supplies a plain `uint`. The return type of `number` wraps that integer in an optional. We've kept zero, but the caller can no longer tell an empty field from a typo.

What if you leave out `return`? Save this shorter version as `main.qq` and run `qq check main.qq`.

```qq expect-error: E116
import std/str

number(s str) ?uint:
 str.parse_u64_strict(s) catch none
```

*Listing 1.4i (without `return`). Trying to use `none` as the parser's fallback*

```text
main.qq:4:32: error[E116]: catch arm must yield 'uint' or exit (use 'return none' in a function returning an optional)
main.qq:4:2: note: success type comes from this call
```

The note points to the call to `str.parse_u64_strict`. On success, it gives us a `uint`. A fallback for that call must also be a `uint`. The `return` lets us leave `number` with `none` because its result type is `?uint`. Put Listing 1.4i back in the file and run `qq test main.qq` again.

## Read a stream one field at a time

A CSV field can contain zero. A file can end between reads. An empty field where we expect a number is an error. The standard library's `Reader.next_u64` keeps those cases separate.

```svg diagram
<svg viewBox="0 0 540 170" xmlns="http://www.w3.org/2000/svg">
  <title>Reading a CSV number can return a value, reach the end of input or fail</title>
  <path class="edge" d="M154 85 H187 V27 H218 M187 85 H218 M187 85 V143 H218"/>
  <rect class="node" x="4" y="63" width="150" height="44" rx="7"/>
  <text class="label" x="79" y="91" text-anchor="middle">next_u64</text>
  <rect class="accent" x="218" y="5" width="130" height="44" rx="7"/>
  <text class="label" x="283" y="33" text-anchor="middle">uint</text>
  <text class="note" x="362" y="33">A number</text>
  <rect class="node" x="218" y="63" width="130" height="44" rx="7"/>
  <text class="label" x="283" y="91" text-anchor="middle">none</text>
  <text class="note" x="362" y="91">End of input</text>
  <rect class="node" x="218" y="121" width="130" height="44" rx="7"/>
  <text class="label" x="283" y="149" text-anchor="middle">Error</text>
  <text class="note" x="362" y="149">badint or badquote</text>
</svg>
```

Find the highest number in the file. Start with the first number so an empty file can never produce a peak of zero.

```qq test
import std/csv
import std/str

type Input = badquote|badint
type Preview = Input-badint

peak(s str) ?uint!Input uses alloc:
 r = csv.reader(s, ',')
 scratch = str.buf_new()
 let n = r.next_u64(&scratch)? else: return none
 while x = r.next_u64(&scratch)?:
  n max= x
 n

preview(s str) ?uint!Preview uses alloc:
 peak(s) catch {badint: none}?

test "an empty field invalidates the preview":
 assert(peak("")? == none)
 assert(preview("0")? == 0)
 assert(peak("24,75,31")? == 75)
 assert(preview("24,")? == none)
 _ = peak("24,") catch {badint: return}?
 assert(false)

test "bad quotes still reach the caller":
 _ = preview("\"24") catch badquote: return
 assert(false)
```

*Listing 1.4j. Finding the highest number in a CSV file*

Run `qq doc std/csv.Reader.next_u64`. Read the name from left to right. The module is `std/csv`, the type is `Reader` and the method is `next_u64`. Look at the result type, `?uint!badquote|badint`, and follow the first call in `peak`.

1. The `?` after the call passes either error on to the caller. On success we're left with a `?uint`.
2. If the file is empty, the `let` guard returns `none`. Otherwise `n` holds the first number, even if it's zero.
3. Each `while x = ...` unwraps the next number and stops on `none`. The update `n max= x` keeps the larger value.

`peak` rejects `"24,"` because the second field is empty. `preview` handles just `badint` by yielding `none`, a valid result for `?uint`. Subtracting `badint` from `Input` leaves `badquote`. The final `?` after the partial `catch` forwards that remaining error.

Save Listing 1.4j as `main.qq` and run `qq test main.qq`. Now replace the body of `preview` with `peak(s) !badint: none` and test again. Both tests still pass. This inline handler passes `badquote` on automatically.

### Handle both errors in one arm

What if a broken quote should clear the preview too? Replace the body of `preview` with `peak(s) catch {badquote|badint: none}`. The `|` lets the two errors share one arm. Change the result type of `preview` to `?uint` and remove the `Preview` alias.

Run `qq check main.qq` before you change the tests. The compiler reports `error[E116]: 'none' requires an optional operand`. Why did `preview("24,")? == none` work a moment ago?

When the result was `?uint!Preview`, the `?` after the call passed `badquote` on and left us a `?uint`. Now `preview` handles both errors. The same `?` unwraps the optional, leaving a `uint` to compare with `none`.

Remove the `?` after both calls to `preview` in the first test. Now we can compare the optional directly with `0` or `none`. Leave the calls to `peak` alone.

Run `qq test main.qq`. The first test passes. The last test still expects `badquote`. This time `preview` returns `none`, so we skip the handler and reach `assert(false)`.

Rename the last test to `bad quotes clear the preview` and replace its body with `assert(preview("\"24") == none)`. Run `qq test main.qq` again. Both tests should pass.

## Keep a rejected field

Suppose the sensor sends `"7%"` and then `"34"`. We'd like to show the first field to the person investigating the bad reading. If we reuse the same buffer for the next field, when should we take a copy?

```qq test
import std/str

test "report the rejected text":
 input = str.buf_from("7%")
 _ = str.parse_u64_strict(input) catch badint:
  text = str.buf_from(input)
  input.clear()
  input.push("34")
  assert(text.as_str() == "7%")
  assert(str.parse_u64_strict(input)? == 34)
  return
 assert(false)
```

*Listing 1.4k. Keeping the rejected text after the input changes*

The percent sign makes the parse fail. Inside `catch badint`, we still have the original bytes. `str.buf_from(input)` copies them into a second buffer. Now we can clear `input` and put the next field in it. The two assertions check both sides of that change. We can still read `"7%"` from `text` and parse 34 from `input`.

Why put the copy inside the handler? Change the first field to `"74"` and run `qq test main.qq`. This time the parser succeeds. We skip the whole handler, including the copy, and reach `assert(false)`. The test expected a rejected field. Put the percent sign back and run the test again.

### When only the parser sees the field

What if the parser reads the field into a private buffer? The caller can't copy it after the call. Instead, the parser can copy the field `s` into an error with the tag `rejected(str.Buf)`. The statement `fail rejected(str.buf_from(s))` gives the error its own buffer.

Just as `high(value)` gave us a number, `catch rejected(text):` gives us a buffer. The handler owns it. A caller that uses `?` instead passes the tag and its buffer on together. The [stability guide](../../STABILITY.md#typed-error-payloads-evolving) explains when qq closes the buffer.

The published v0.8.21 SDK runs Listings 1.4f and 1.4k. It can check a program with a `rejected(str.Buf)` error, but it can't run it. On that release, copy the input in the handler as we did in Listing 1.4k. To pass the buffer in the error itself, use a compiler built from the current source with its matching standard library.

## Accept a limit on the command line

Let's go back to the [first program](getting-started.md). Give the person running it a choice. If they leave out the limit, use 20. If they supply a limit that isn't a number, tell them.

```qq run
import std/os
import std/str

main() !badint uses io:
 limit = str.parse_u64_strict(os.arg_at(1) ?? "20")?
 readings = [18,21,20,17]
 count = 0
 for n in readings if n>=limit: count++
 print_u(count)
```

*Listing 1.4l. Using a default only when the argument is missing*

`main` takes no parameters. The program name occupies position zero, so `os.arg_at(1)` looks up the first argument after it. Save the listing as `main.qq`. In a shell, put arguments for the program after `--`.

```sh
qq run main.qq
qq run main.qq -- 21
qq run main.qq -- ""
```

The first command prints `2`. The second prints `1`. The third supplies an empty string. It's present, so `??` passes it to the parser unchanged. The parser rejects it and `?` forwards `badint` out of `main`. The program writes `qq error: badint` to standard error and exits with status 1.

An integer returned by `main` sets the process status, even when qq infers the result type. For example, `main(): 7` exits with status 7. To print the number instead, use `main() uses io: print_u(7)`.

## Rules

- Use `?T` when the value might be absent. Use `??` to keep going with a default.
- Use `let n = raw else: return 50` to leave early. Only a present value reaches the next line.
- Use `T!E` when a caller needs the reason. Handle it with `catch` or propagate it with `?`.
- With `?T!E`, deal with the error first. A successful call can still give you `none`.

## Summary

You gave a missing argument a default and let a bad one reach the caller. You also kept a copy of a rejected field so the caller could reuse its input buffer. That copy needed `alloc`. Next we'll see [how effects travel through calls](effects-and-capabilities.md).
