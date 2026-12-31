"""Inline calls and byte views for the shared scalar MIR comparisons."""

import math

SOURCE = """
lcm(a,b uint) uint { if a==0||b==0: return 0; g=gcd(a,b); if g==0: 0 else: (a/g)*b }

inline_fold(s str,lo,hi,stop uint) uint:
 limit=hi
 acc=3
 for i in lo..=limit if (i&1)==0:
  if i==stop: return (s[i] as uint)+71/(hi-i)
  if i==2: continue
  if i==8: break
  if i==lo: limit=lo
  acc+=i
 acc

inline_branch(s str,lo,hi,stop uint) uint:
 tag=21
 if lo==0:
  v=hi+5
  tag+=v
 elif lo==2:
  tag+=7
 else: tag+=lo
 tag+inline_fold(hi=hi,stop=stop,s=s,lo=lo)

inline_caller(s str,lo,hi,stop uint) uint:
 ((s[0] as uint)+lo+903)+inline_branch(s,lo,hi,stop)

view_u32(s const []byte,i uint) uint:
 if i>s.len || s.len-i<4: return 0
 (s[i] as uint)|((s[i+1] as uint)<<8)|((s[i+2] as uint)<<16)|((s[i+3] as uint)<<24)

byte_at(s const []byte,i uint) uint: s[i] as uint

view_pick(a,b const []byte,i uint,second bool) uint:
 s const []byte=a
 if second: s=b
 if i>=s.len: return 0
 s.len+byte_at(i=i,s=s)

view_other(a,b const []byte,i uint) uint:
 if i>=a.len: return 0
 byte_at(b,i)

byte_scan(s const []byte,i,end uint) uint:
 while i<end && (s[i]=='@'||s[i]=='!'): i++
 i

byte_equal(a,b const []byte,i,d uint) bool: a[i]==b[1/d]
byte_members(s const []byte,i uint) bool: s[i] in '!',17,255
byte_chain(s const []byte,i uint) bool: 0<s[i]<=128
byte_add(s const []byte,i uint) bool: s[i]+1==0

mutable_bytes(s bytes,i uint) uint:
 if i>=s.len: return s.len
 (s[i] as uint)+256

mutable_slice(s []byte,i uint) uint:
 if i<s.len: return (s[i] as uint)+s.len
 256
"""

UNSUPPORTED = (
    "store_bytes(s bytes,i uint) uint { s[i]=0; s.len }\n",
    "store_slice(s []byte,i uint) uint { s[i]=0; s.len }\n",
    "signed_byte(s const []i8) uint: s.len\n",
    "wide_slice(s const []word) uint: s.len\n",
    "view_identity(a,b const []byte) bool uses mem: a.ptr==b.ptr\n",
    "view_equal(a,b const []byte) bool: a==b\n",
    "optional_byte(s const []byte,i uint) bool: s?[i]!=none\n",
    "return_view(s const []byte) const []byte: s\n",
    "default_view() uint { s const []byte; s.len }\n",
    "signed_add(s const []byte,i uint) bool: (s[i] as i8)+1==0\n",
)


def budget_source(body):
    return ("inline_budget(x uint) uint:\n v=x\n if x>1:\n"
            + "  v+=1\n" * body
            + " v\ninline_budget_call(x uint) uint: 100+inline_budget(x)\n")


def budget_selection(arms):
    return ("inline_budget(x uint) uint:\n match x:\n"
            + "".join(f"  {i}: x+{i + 1}\n" for i in range(arms))
            + "  _: x\ninline_budget_call(x uint) uint: 100+inline_budget(x)\n")


def fold(data, view, lo, hi, stop):
    acc = 3
    for i in range(lo, hi + 1):
        if i % 2:
            continue
        if i == stop:
            if view or i >= len(data):
                return 1, 0
            if i == hi:
                return 2, 0
            return 0, data[i] + 71 // (hi - i)
        if i == 2:
            continue
        if i == 8:
            break
        acc += i
    return 0, acc


def inline_cases(data, mask, first):
    values = (0, 1, 2, 3, 5, 12, 35, 1 << 32, 1 << 63, mask - 1, mask)
    for a in values:
        for b in values:
            yield first, (a, b), 0, math.lcm(a, b) & mask

    for lo, hi in ((0, 0), (0, 1), (0, 6), (1, 8), (2, 9), (5, 3),
                   (mask - 2, mask), (mask - 1, mask - 1), (mask, mask)):
        tag = 21 + (hi + 5 if lo == 0 else 7 if lo == 2 else lo)
        for view in (0, 1):
            for stop in sorted({0, 2, 6, 8, hi, mask - 1, mask}):
                args = view, lo, hi, stop
                status, result = fold(data, *args)
                yield first + 1, args, status, result & mask
                yield first + 2, args, status, 0 if status else (tag + result) & mask
                if view:
                    yield first + 3, args, 1, 0
                else:
                    result = (result + tag + data[0] + lo + 903) & mask
                    yield first + 3, args, status, 0 if status else result


def view_cases(data, mask, first):
    views = (data, b"")
    for i in (*range(len(data) + 2), 1 << 63, mask):
        for v, view in enumerate(views):
            chunk = view[i:i + 4]
            yield first, (v, i), 0, int.from_bytes(chunk, "little") if len(chunk) == 4 else 0
            yield first + 1, (v, i), int(i >= len(view)), view[i] if i < len(view) else 0
            for w, other in enumerate(views):
                for second, chosen in enumerate((view, other)):
                    value = len(chosen) + chosen[i] if i < len(chosen) else 0
                    yield first + 2, (v, w, i, second), 0, value
                if i >= len(view):
                    yield first + 3, (v, w, i), 0, 0
                else:
                    yield first + 3, (v, w, i), int(i >= len(other)), other[i] if i < len(other) else 0

            for end in (0, len(data), len(data) + 1, mask):
                j = i
                while j < end and j < len(view) and view[j] in (64, 33):
                    j += 1
                status = int(j < end and j >= len(view))
                yield first + 4, (v, i, end), status, 0 if status else j
            for w, other in enumerate(views):
                for d in (0, 1, 2, mask):
                    status = 1 if i >= len(view) else 2 if not d else int(1 // d >= len(other))
                    result = 0 if status else int(view[i] == other[1 // d])
                    yield first + 5, (v, w, i, d), status, result
            valid = i < len(view)
            yield first + 6, (v, i), int(not valid), int(valid and view[i] in (33, 17, 255))
            yield first + 7, (v, i), int(not valid), int(valid and 0 < view[i] <= 128)
            yield first + 8, (v, i), int(not valid), int(valid and view[i] == 255)
            yield first + 9, (v, i), 0, view[i] + 256 if valid else len(view)
            yield first + 10, (v, i), 0, view[i] + len(view) if valid else 256
