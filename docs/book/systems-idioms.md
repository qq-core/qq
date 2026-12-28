# Systems idioms

In [Getting started](getting-started.md), we counted readings from a thermometer. Now it sends its location before the readings. The receiver gets one message at a time and reuses the same buffer for the next one. You want to print some names straight away and keep others until the end of a batch.

You have three decisions to make. How do you recognise a complete message? Who owns the bytes when the next message arrives? What happens when you run out of room?

## Borrow the part you need

Call one message a *frame*. The first two bytes give the length of the name, most significant byte first. The rest of the frame must contain exactly that many bytes. Here's the frame for `bay`, with each byte shown in hexadecimal.

```svg diagram
<svg viewBox="0 0 360 146">
  <title>The two length bytes 00 03 describe the three bytes 62 61 79 for bay</title>
  <text class="note" x="81" y="20" text-anchor="middle">length</text>
  <text class="note" x="246" y="20" text-anchor="middle">name</text>
  <rect class="node" x="18" y="32" width="60" height="40" rx="5"/>
  <rect class="node" x="84" y="32" width="60" height="40" rx="5"/>
  <rect class="accent" x="150" y="32" width="60" height="40" rx="5"/>
  <rect class="accent" x="216" y="32" width="60" height="40" rx="5"/>
  <rect class="accent" x="282" y="32" width="60" height="40" rx="5"/>
  <text class="label" x="48" y="57" text-anchor="middle">00</text>
  <text class="label" x="114" y="57" text-anchor="middle">03</text>
  <text class="label" x="180" y="57" text-anchor="middle">62</text>
  <text class="label" x="246" y="57" text-anchor="middle">61</text>
  <text class="label" x="312" y="57" text-anchor="middle">79</text>
  <text class="label" x="180" y="96" text-anchor="middle">b</text>
  <text class="label" x="246" y="96" text-anchor="middle">a</text>
  <text class="label" x="312" y="96" text-anchor="middle">y</text>
  <path class="edge" d="M150 104 V111 H342 V104"/>
  <text class="note" x="246" y="134" text-anchor="middle">frame[2..]</text>
</svg>
```

```qq run playground
import std/bytes

payload(frame const []byte) ?str:
 n = bytes.read_u16_be_checked(frame,0)?
 if n != frame.len-2: return none
 frame[2..]

main() uses io:
 puts(payload("\x00\x03bay") ?? "invalid")
 puts(payload("\x00\x03ba") ?? "invalid")
```

*Listing 4.1a. Reading a complete name and a short one*

The program prints `bay` and then `invalid`. Cover the last byte in the diagram. The header still promises three bytes, but only `b` and `a` are left. That's the second call.

Let's follow the first call through `payload`. You can look up the reader with `qq doc std/bytes.read_u16_be_checked`.

1. The reader starts at offset zero. It reads `00 03` as the number 3. If either byte is missing, it returns `none` and the `?` returns from `payload`. That's why it's safe to subtract two on the next line.
2. Five bytes arrived. Subtract the two header bytes and you have exactly the three bytes you expected. An extra byte would fail this check too. Try `"\x00\x03bays"` in the second call.
3. `frame[2..]` gives you a [view of the name](borrowing-and-views.md#give-the-printer-just-the-name). The bytes stay in the caller's buffer. There's no copy.

Now try `"\x00\x00"` instead. Will it print `invalid`? Run it and you'll see a blank line. The name is empty, but it's present. Just as [zero is a reading](optionals-and-errors.md#keep-zero), an empty name is a value. The `??` only supplies `"invalid"` for `none`.

The length counts bytes. In UTF-8, `é` takes two. A name can also have the right length and contain invalid text. We'll test both cases later.

If you're reading a stream, separate the frames first. A single read could give you half a frame or two at once.

## Decide when to replace the output

Now work in the other direction. A two-byte length can represent at most 65,535. `bytes.push_u16_be` writes the low 16 bits of its argument. Give it 65,536 and you get a length of zero.

Check the limit while the previous frame is still intact.

```qq test
import std/bytes
import std/str

encode(out *Buf,text str)!too_long uses alloc:
 text.len <= 0xffff else too_long
 out.clear()
 bytes.push_u16_be(out,text.len)
 out.push(text)

test "a rejected name leaves the last frame intact":
 out = str.buf_with_cap(16)
 encode(&out,"bay")?
 assert(out == "\x00\x03bay")
 encode(&out,"")?
 assert(out == "\x00\x00")
 large = str.repeat("x",65536)
 encode(&out,large[..65535])?
 assert(out.len == 65537 && out[..2] == "\xff\xff")
 encode(&out,large) catch too_long:
  assert(out.len == 65537 && out[..2] == "\xff\xff")
  assert(out[2..] == large[..65535])
  return
 assert(false)
```

*Listing 4.1b. Testing both sides of the largest length*

`out.clear()` sets the length to zero and keeps the storage. The first two names fit the initial capacity of 16 bytes. Writing the largest name grows the buffer. Finish using any view of the previous frame before calling `encode` again.

Save Listing 4.1b as `main.qq` and run `qq test main.qq`. Move `out.clear()` above the guard and run the test again. The last call still reports `too_long`, but the test fails. The caller lost a frame it could have sent. Put the guard back first.

## Keep names for one batch

If you only need a name while printing it, use the view from `payload`. If you need it after you refill the input buffer, copy it. When a group of names all expire together, you can keep their copies in one arena.

`mem.arena_new(8)` gives you eight bytes of storage. `dup` copies a string into the unused space and returns a view of the copy. What happens if you reset the arena as soon as you've copied the name?

```qq expect-error: E130
import std/mem

main() uses alloc io:
 batch = mem.arena_new(8)
 name = batch.dup("bay") else return
 batch.reset()
 puts(name)
```

*Listing 4.1c. Reusing the arena too soon*

Run `qq check main.qq`.

```text
main.qq:7:7: error[E130]: use of 'name' invalidated by mutation of 'batch'
main.qq:6:2: note: borrow invalidated here
main.qq:5:2: note: view declared here
```

Read the notes from the bottom up. Line 5 borrows the copy. Line 6 makes those bytes available for the next batch. Line 7 still wants to print them. We need to swap the last two lines.

```qq run playground
import std/mem

main() uses alloc io:
 batch = mem.arena_new(8)
 name = batch.dup("bay") else return
 puts(name)
 batch.reset()
```

*Listing 4.1d. Finishing with a view before resetting its arena*

Run the program. This time you see `bay`. The variable `name` is still in scope at `reset`, but you've finished using it.

Try changing `puts(name)` to `defer puts(name)` and run `qq check main.qq` again. Which line does `E130` point to now? Line 6 schedules the print. It would run at the end of `main`, after the reset on line 7. Compare the notes with those in [the ticket printer example](diagnostics-walkthrough.md#e130-which-operation-came-last). Remove `defer` and run the program again.

### Fit two names in eight bytes

Can we keep both `bay` and `porch` in eight bytes? Together the frames take twelve bytes.

We can leave both headers behind. Let's write `remember` to check each frame and copy just the name. The first test gives us eight bytes. Each of the other two gives us three. Once you've filled a three-byte arena with `bay`, which name would fit if you started a fresh batch, `x` or `porch`?

```qq test
import std/bytes
import std/mem
import std/str

payload(frame const []byte) ?str:
 n = bytes.read_u16_be_checked(frame,0)?
 if n != frame.len-2: return none
 frame[2..]

remember(batch *mem.Arena,frame const []byte) str!bad_frame|too_long|full uses alloc:
 name = payload(frame) else bad_frame
 name.len <= batch.cap else too_long
 batch.dup(name) else full

test "reuse the input before reusing the batch":
 input = str.buf_from("\x00\x03bay")
 batch = mem.arena_new(8)
 first = remember(&batch,input)?
 input.clear()
 input.push("\x00\x05porch")
 second = remember(&batch,input)?
 assert(first == "bay" && second == "porch")
 batch.reset()
 assert(remember(&batch,"\x00\x08workshop")? == "workshop")

test "discard a bad frame and retry a good one":
 batch = mem.arena_new(3)
 result = remember(&batch,"\x00\x03ba") catch {bad_frame: "rejected"}?
 assert(result == "rejected")
 assert(remember(&batch,"\x00\x03bay")? == "bay")
 assert(remember(&batch,"\x00\x00")? == "")
 frame = "\x00\x01x"
 _ = remember(&batch,frame) catch {
  full: {
   batch.reset()
   assert(remember(&batch,frame)? == "x")
   return
  }
 }?
 assert(false)

test "porch is too long even for an empty batch":
 batch = mem.arena_new(3)
 _ = remember(&batch,"\x00\x05porch") catch {too_long: return}?
 assert(false)
```

*Listing 4.1e. Keeping two names while the input changes*

Run `qq test main.qq` with Listing 4.1e. The first test spends three bytes on `bay` and five on `porch`. Clearing `input` leaves the first copy in the arena. Once you've used both names, `reset` lets you spend all eight bytes on `workshop`. Leaving the scope closes the arena.

Now look at the order of the checks in `remember`. Each error tells the caller what to do next.

- `bad_frame` means the header is missing or the length is wrong. Discard the frame. In the second test, the rejected frame leaves all three bytes free for `bay`.
- `too_long` means the name exceeds `batch.cap`, the capacity of the whole arena. The frame for `porch` is valid. We need more space to keep it.
- `full` means the name fits in a fresh batch. In the second test, `bay` takes the last byte. An empty name still fits, but `x` needs one more byte. Once we've finished with `bay`, we reset the arena and try the very same frame again.

Notice the `return` after the second attempt. It ends the test once we've seen `full` and saved `x`. If the first attempt had succeeded, we'd have gone straight to `assert(false)`.

Try removing `name.len <= batch.cap else too_long`. Which test fails? The last test expects `too_long`, but `dup` can only tell us that the copy didn't fit. We get `full` instead. The [partial `catch`](optionals-and-errors.md#read-a-stream-one-field-at-a-time) handles only `too_long`, so the final `?` passes `full` to the test runner. Put the check back and run all three tests again.

## Give the decoder difficult inputs

Random bytes alone rarely give you a valid length. Start with random bytes, then write a length that fits. Change just that length to make the same data one byte too short or one byte too long.

```qq test
import std/bytes
import std/str
import std/testing

payload(frame const []byte) ?str:
 n = bytes.read_u16_be_checked(frame,0)?
 if n != frame.len-2: return none
 frame[2..]

_probe(frame []byte):
 if frame.len < 2:
  assert(payload(frame) == none)
  return
 n = frame.len-2
 bytes.write_u16_be(frame,0,n)
 data = payload(frame) else trap()
 assert(data == frame[2..])
 bytes.write_u16_be(frame,0,n+1)
 assert(payload(frame) == none)
 if n > 0:
  bytes.write_u16_be(frame,0,n-1)
  assert(payload(frame) == none)

test "try exact, short and trailing input":
 assert(payload("\x00\x03bay")? == "bay")
 assert(payload("") == none)
 assert(payload("\x00") == none)
 assert(payload("\x00\x00")? == "")
 assert(payload("\x00\x01ab") == none)
 assert(payload("\x00\x02é")? == "é")
 assert(!str.is_utf8(payload("\x00\x01\xff")?))
 wide byte[258]
 wide[0] = 1
 wide[1] = 0
 assert(payload(wide)?.len == 256)
 testing.fuzz_bytes(37,512,260,_probe)
```

*Listing 4.1f. Trying several lengths against the same bytes*

Follow one visit to `_probe` with a five-byte frame. Two bytes go to the header, leaving three. First we write 3 and check the returned bytes. Then we write 4, promising one more byte than we have. Finally we write 2, leaving a trailing byte. Both changes must give us `none`.

Why keep the fixed examples as well? The writer and reader could agree on the wrong byte order. The literal frame for `bay` fixes the order independently. The 256-byte name needs the high byte, so a reader that looks only at the low byte fails too.

Remember the name `é`? The test gives it a length of two. The frame `"\x00\x01\xff"` contains the one byte it promised, so `payload` accepts it. The separate call to `str.is_utf8` tells us that `ff` on its own is invalid UTF-8.

`testing.fuzz_bytes` calls `_probe` 512 times with lengths from 0 to 260 inclusive. It reuses one buffer. At most 258 bytes follow the header, so even `n+1` fits in the length field. The seed is 37. Keep the seed, iteration count, maximum length and library version together so you can replay a failure.

Replace the contents of `main.qq` with Listing 4.1f and run both commands.

```sh
qq test -k exact main.qq
qq test --diff main.qq
```

Check that each command ran one test. The first looks for `exact` in the test name. If you see `0 tests`, check the file you saved. A filter that matches nothing can finish successfully. The second command compares the results from two backends.

Try replacing `read_u16_be_checked` with `read_u16_le_checked`. Now `00 03` means 768. We have only three bytes for `bay`, so the first call returns `none` and the `?` fails the test. Restore the big-endian read and run both commands again.

When a generated case finds a mistake, reduce it to the shortest frame that still fails. Add that frame beside the other fixed examples before you fix the reader.

## Check what the program relies on

Keep Listing 4.1f in `main.qq`. Does `payload` allocate memory to read a name? What about the test that generates 512 inputs?

```sh
qq cost --fn payload --json main.qq
qq cost --fn testing.fuzz_bytes --json main.qq
qq safety --tests --json main.qq
```

For `payload`, `inferred_effects` is empty and both `alloc_sites` and `realloc_sites` are zero. Those counts cover direct calls to the `alloc` and `realloc` built-ins. Now look at `testing.fuzz_bytes`. Its counts are also zero. Its `inferred_effects` includes `alloc` because it calls `str.buf_with_cap` for the buffer.

In the safety report, `root_unsafe_blocks` and `root_uses_mem` are both zero. You wrote the whole test without a `trust` block or a `mem` declaration. Now look for `str.buf_with_cap` and `str.Buf.close` in `reachable_trust_sites`. Those calls create and release the buffer that `testing.fuzz_bytes` uses to generate inputs.

Run `qq safety --json main.qq` without `--tests`. Those two entries disappear. Only the test calls `testing.fuzz_bytes` in this file. You can use the same comparison to [trace the calls your own code can reach](tooling-and-debugging.md#see-which-code-a-call-can-reach).

Check `unresolved_obligations` and `assumed` too. A successful check can leave both non-zero. [Trust and auditing](trust-and-auditing.md#read-an-assumption) shows how to read those counts.

## Rules

- Check the header before subtracting its size. Check the new length before clearing the old output.
- Borrow while the input stays put. Copy what must outlive it and reset the arena after the last use of those copies.
- Before you retry a frame, check that its name will fit in an empty batch.
- Test a valid frame, a short frame and one with an extra byte. Keep a few examples independent of the encoder.

## Where to look next

- For the rules behind a borrowed result or automatic cleanup, see the [language specification](../../SPEC.md).
- To find a checked reader for another integer width, see [`std/bytes` in the library reference](https://qq-lang.com/library/#bytes).
- Before relying on a report field or library module between releases, check the [stability guide](../../STABILITY.md). It currently lists `bytes` and `mem` as stable and `testing` as evolving.
- For a compact example to keep next to your editor, open [ai.txt](../../ai.txt).

## Summary

The first program in this book had four readings ready to use. Now you can check a message as it arrives, keep the part you need and reuse the buffer for the next one. When you design your own format, try the same exercise with a pencil first. Draw the shortest valid message, cross out its last byte and decide what your caller should see.
