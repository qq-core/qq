# Systems idioms

A thermometer sends its location before the readings. The receiver gets one message at a time and reuses the same buffer for the next one. You want to print some names straight away and keep others until the end of a batch.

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

The program prints `bay` and then `invalid`. Change the second frame to `"\x00\x03bays"`. An extra byte makes it invalid too. If you're reading a stream, separate the frames first. A single read could give you half a frame or two at once.

The order of the checks matters. `read_u16_be_checked` returns `none` when either length byte is missing. The `?` returns from `payload` in that case. By the time you subtract two, you know you have at least two bytes. Even `"\x00\x00"` is a complete frame. Its name is empty.

`frame[2..]` lends the caller the bytes after the header. There's no copy and no text decoding. The length counts bytes, so a name containing just `é` in UTF-8 needs a length of two. If your application requires valid UTF-8, import `std/str` and check `str.is_utf8(name)`. The frame `"\x00\x01\xff"` has the right length, but its one-byte name fails that check.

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

Try moving `out.clear()` above the guard and run `qq test main.qq`. The last call still reports `too_long`, but the test fails. The caller lost a frame it could have sent. Put the guard back first.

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

Run the program. This time you see `bay`. The variable `name` is still in scope at `reset`, but you've finished using it. That's the distinction the compiler needed.

### Fit two names in eight bytes

Can we keep both `bay` and `porch` in those eight bytes? Count the letters, then remember that each name came with a two-byte header.

Each call to `remember` checks one frame and copies only the name. Give the caller a separate error for each decision it needs to make. It can discard a bad frame. If a name fits in an empty arena but won't fit in the remaining space, it can finish the batch and try the same frame again.

```qq test
import std/bytes
import std/mem
import std/str

payload(frame const []byte) ?str:
 n = bytes.read_u16_be_checked(frame,0)?
 if n != frame.len-2: return none
 frame[2..]

remember(batch *mem.Arena,frame const []byte) str!bad_frame|full uses alloc:
 name = payload(frame) else bad_frame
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

test "a bad frame takes no space":
 batch = mem.arena_new(3)
 result = remember(&batch,"\x00\x03ba") catch {bad_frame: "rejected"}?
 assert(result == "rejected")
 assert(remember(&batch,"\x00\x03bay")? == "bay")
 _ = remember(&batch,"\x00\x01x") catch {full: return}?
 assert(false)
```

*Listing 4.1e. Keeping two names while the input changes*

The first test spends three bytes on `bay` and five on `porch`. The second copy leaves the first one in place. Once you've used both names, `reset` lets you spend all eight bytes on `workshop`. Leaving the scope closes the arena.

The second test has room for just `bay`. If the rejected frame used even one byte, the next call would fail. With all three bytes taken, the final one-byte name must give `full`. An empty name would still fit. See [optionals and errors](optionals-and-errors.md) for the two partial `catch` expressions.

One limit remains. A name longer than the entire arena will never fit, even in a fresh batch. Check that limit before deciding to retry.

## Give the decoder difficult inputs

Random bytes alone rarely give you a valid length. Start with random bytes, then write a length that fits. Change just that length to make the same data one byte too short or one byte too long.

```qq test
import std/bytes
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
 wide byte[258]
 wide[0] = 1
 wide[1] = 0
 assert(payload(wide)?.len == 256)
 testing.fuzz_bytes(37,512,260,_probe)
```

*Listing 4.1f. Trying several lengths against the same bytes*

Follow one visit to `_probe` with a five-byte frame. Two bytes go to the header, leaving three. First we write 3 and check the returned bytes. Then we write 4, promising one more byte than we have. Finally we write 2, leaving a trailing byte. Both changes must give us `none`.

Why keep the fixed examples as well? The writer and reader could agree on the wrong byte order. The literal frame for `bay` fixes the order independently. The 256-byte name needs the high byte, so a reader that looks only at the low byte fails too.

`testing.fuzz_bytes` calls `_probe` 512 times with lengths from 0 to 260 inclusive. It reuses one buffer. At most 258 bytes follow the header, so even `n+1` fits in the length field. The seed is 37. Keep the seed, iteration count, maximum length and library version together so you can replay a failure.

```sh
qq test -k exact main.qq
qq test --diff main.qq
```

The first command selects the test by part of its name. The second compares backends. Try replacing `read_u16_be_checked` with `read_u16_le_checked`. The first call now returns `none`, so `?` fails the test. Restore the big-endian read and run both commands again.

When a generated case finds a mistake, reduce it to the shortest frame that still fails. Add that frame beside the other fixed examples before you fix the reader.

## Check what the program relies on

Save Listing 4.1f as `main.qq` and inspect two reports.

```sh
qq cost --fn payload --json main.qq
qq safety --tests --json main.qq
```

For `payload`, `inferred_effects` is empty and both `alloc_sites` and `realloc_sites` are zero. The site counts describe calls in the function itself. They don't count allocations inside another function.

The safety report shows `root_unsafe_blocks` and `root_uses_mem` are both zero. You wrote the whole test without a `trust` block or a `mem` declaration. Now look at `reachable_trust_sites`. The test uses a library buffer to generate inputs. You'll find its allocation and cleanup there. Check `unresolved_obligations` and `assumed` too. A successful check can leave both non-zero.

## Rules

- Check the header before subtracting its size. Check the new length before clearing the old output.
- Borrow while the input stays put. Copy what must outlive it and reset the arena after the last use of those copies.
- Test a valid frame, a short frame and one with an extra byte. Keep a few examples independent of the encoder.

## Where to look next

- For the rules behind a borrowed result or automatic cleanup, see the [language specification](../../SPEC.md).
- To find a checked reader for another integer width, look up `std/bytes` in the [library reference](https://qq-lang.com/library/).
- Before relying on a report field or library module between releases, check the [stability guide](../../STABILITY.md). It currently lists `bytes` and `mem` as stable and `testing` as evolving.
- For a compact example to keep next to your editor, open [ai.txt](../../ai.txt).

## Summary

The first program in this book had four readings ready to use. Now you can check a message as it arrives, keep the part you need and reuse the buffer for the next one. When you design your own format, try the same exercise with a pencil first. Draw the shortest valid message, cross out its last byte and decide what your caller should see.
