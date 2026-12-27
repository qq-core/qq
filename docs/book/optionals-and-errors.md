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

*Listing 1.4b. Handling a missing sample in two ways*

In `samples?[1]?`, the first question mark belongs to the index. The last one unwraps the result. If the byte is missing, `average` returns `none` straight away. Otherwise the final expression supplies a `uint` and qq wraps it as a present value.

`required` has a stricter rule. It needs both samples. The guard `average(samples) else short` unwraps the average or runs `fail short`. The `!short` in the signature tells callers to handle that error. Use `x = opt else return fallback` to leave the function with a normal result instead.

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

*Listing 1.4c. Distinguishing a missing packet from a missing field*

Assigning `field` to `found` adds a present outer layer. Comparing with `none` checks just that layer. The test unwraps it with `found?` to check the inner value. The space between the two question marks in `? ?uint` keeps them separate.

Look at the last four lines. A default of 7 fills `missing`. Why doesn't it fill `found`? The assignment `??=` only looks at the outer layer. We found a packet, so that layer is already present. Its field stays empty.

## Name the errors a caller can handle

Now suppose the sensor sends decimal text. The display knows that `255` means the sensor is offline. We'd like the parser to keep the actual number when it rejects a value over 100. Follow `"255"` through the two functions in Listing 1.4d.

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
 assert(humidity("100")? == 100)
 assert(display("0") == "dry")
 assert(display("1_0") == "check the digits")
 assert(display("101") == "out of range")
 assert(display("255") == "sensor offline")
```

*Listing 1.4d. Keeping the number that was out of range*

`uint!Reading` means the function returns a `uint` or fails with an error in `Reading`. The alias names two tags. `badint` carries no value. `high(uint)` carries the number.

1. The digits in `"255"` make a perfectly good integer. The parser succeeds, so `n` in `humidity` is 255.
2. Humidity can't exceed 100. The statement `fail high(n)` sends the number back inside the error.
3. In `display`, the arm `high(value)` gives the number a name again. The comparison with 255 succeeds, so you see `"sensor offline"`.

Try tracing `"101"` and `"0"` the same way. Only one of them reaches the last line of `display`.

`str.parse_u64_strict` accepts decimal digits and rejects an empty string, separators and overflow. The `?` after that call passes `badint` to the caller. For an error with a payload it passes the value along too.

Save this example as `humidity.qq` and run `qq sigs --no-deps --json humidity.qq`. Look for `"err_payloads":{"high":"uint"}`. The [stability guide](../../STABILITY.md) covers the evolving payload format.

## Declare and propagate separately

A return type lists the errors a function can report. You still choose what to do at each call. Try checking this file.

```qq expect-error: E112
import std/str

reading(s str) uint!badint:
 str.parse_u64_strict(s)
```

*Listing 1.4e. Leaving a parser error unhandled*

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

*Listing 1.4f. Forwarding the parser error*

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

*Listing 1.4g. Treating invalid input as a missing value*

`catch return none` exits `number` if parsing fails. On success the parser supplies a plain `uint`. The return type of `number` wraps that integer in an optional. We've kept zero, but the caller can no longer tell an empty field from a typo.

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
 n = r.next_u64(&scratch)? else return none
 while x = r.next_u64(&scratch)?:
  n max= x
 n

preview(s str) ?uint!Preview uses alloc:
 peak(s) catch {badint: none}?

test "an empty field invalidates the preview":
 assert(peak("")? == none)
 assert(peak("0")? == 0)
 assert(peak("24,75,31")? == 75)
 assert(preview("24,")? == none)
 _ = peak("24,") catch {badint: return}?
 assert(false)

test "bad quotes still reach the caller":
 _ = preview("\"24") catch badquote: return
 assert(false)
```

*Listing 1.4h. Finding the highest number in a CSV file*

The return type of `next_u64` is `?uint!badquote|badint`. The first `?` after a call propagates errors and leaves a `?uint`. The guard handles an empty input. Each `while x = ...` unwraps the next number and stops on `none`. The update `n max= x` keeps the larger value.

`peak` rejects `"24,"` because the second field is empty. `preview` handles just `badint` by yielding `none`, a valid result for `?uint`. Subtracting `badint` from `Input` leaves `badquote`. The final `?` after the partial `catch` forwards that remaining error.

Try replacing the body of `preview` with `peak(s) !badint: none`. This inline handler passes unmatched errors on automatically. Run the tests again. The broken quote still has to reach the caller.

If both errors should clear the preview, `peak(s) catch {badquote|badint: none}` groups them in one arm. Change the result type of `preview` to `?uint` and remove the unused `Preview` alias. Remove the `?` from the call to `preview("24,")` and replace the last test body with `assert(preview("\"24") == none)`.

## Keep a rejected field

A byte offset or a number usually tells the caller enough. To report the original text after the caller reuses its input buffer, copy the text into an owner on the error path.

```qq test
import std/str

parse(s str) uint!rejected(str.Buf) uses alloc:
 str.parse_u64_strict(s) catch badint: fail rejected(str.buf_from(s))

test "report the rejected text":
 input = str.buf_from("7%")
 _ = parse(input) catch rejected(text):
  input.clear()
  input.push("34")
  assert(text.as_str() == "7%")
  return
 assert(false)
```

*Listing 1.4i. Keeping the rejected text after the input changes*

`fail` moves the buffer into the error. The handler owns `text`. Reusing `input` leaves the copy intact. qq closes the copy when the handler returns. If a handler discards the payload with `catch _: ...`, qq closes it before running the handler. The [language specification](../../SPEC.md) covers cleanup on early returns and propagation.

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

*Listing 1.4j. Using a default only when the argument is missing*

`main` takes no parameters. The program name occupies position zero, so `os.arg_at(1)` looks up the first argument after it. Save the listing as `main.qq`. In a shell, put arguments for the program after `--`.

```sh
qq run main.qq
qq run main.qq -- 21
qq run main.qq -- ""
```

The first command prints `2`. The second prints `1`. The third supplies an empty string. It's present, so `??` passes it to the parser unchanged. The parser rejects it and `?` forwards `badint` out of `main`. The program writes `qq error: badint` to standard error and exits with status 1.

An integer returned by `main` sets the process status, even when qq infers the result type. For example, `main(): 7` exits with status 7. To print the number instead, use `main() uses io: print_u(7)`.

## Rules

- Use `?T` when the value might be absent. Use `??` for a default and `else` when the missing case should take another path.
- Use `T!E` when a caller needs the reason. Handle it with `catch` or propagate it with `?`.
- With `?T!E`, deal with the error first. A successful call can still give you `none`.

## Summary

You gave a missing argument a default and let a bad one reach the caller. You also kept a copy of a rejected field so the caller could reuse its input buffer. That copy needed `alloc`. Next we'll see [how effects travel through calls](effects-and-capabilities.md).
