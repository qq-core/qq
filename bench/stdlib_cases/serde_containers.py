from . import TortureCase


def cases_serde_containers() -> list[TortureCase]:
    f65 = "\n ".join([f"f{i} uint" for i in range(65)])
    return [
        TortureCase(
            group="serde_containers",
            name="str_decimal_bytes",
            code=r"""import std/str

parsed(s str) ?uint:
 n=str.parse_u64(s) !badint: return none
 n

// Each short field retains at least one digit after any single replacement.
digits(s str) ?uint:
 n=0
 for b in s:
  if b=='_': continue
  if b<'0'||b>'9': return none
  n=n*10+(b-'0')
 n

main() uses io:
 row byte[8]=['0','_','0','_','3','_','4','_']
 for n in 4..9:
  for i..n:
   saved=row[i]
   for x..256:
    row[i]=x as byte
    s=row[..n] as str
    if parsed(s)!=digits(s) {puts("BUG:decimal byte");return}
   row[i]=saved
 // Separators consume no digits at the exact unsigned limit.
 for s in ["1844674407370955161___5","18446744073709551615___"]:
  if parsed(s)!=0xffff_ffff_ffff_ffff {puts("BUG:decimal limit");return}
 for s in ["1844674407370955161___6","18446744073709551615___0"]:
  if parsed(s)!=none {puts("BUG:decimal overflow");return}
 // Vary leading zeros and separators across two eight-byte groups.
 for pair in [("00000000000000018446744073709551615","00000000000000018446744073709551616"),
              ("_______________18446744_07370955_1615","_______________18446744_07370955_1616")]:
  limit,over=pair
  for i..16:
   if parsed(limit[i..])!=0xffff_ffff_ffff_ffff||parsed(over[i..])!=none:
    puts("BUG:padded unsigned decimal limit")
    return
 puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="serde_bin_oom_and_json_bugs",
            single_threaded=True,
            expected_severity="P1_CORRUPTION",
            code=f"""import std/serde
import std/str

struct Rec:
 s str.Buf
 n uint
Rec.close() uses alloc: s.close()

struct OptBuf:
 s ?str.Buf

struct Big65:
 {f65}

try_from_bin(data []byte) bool uses alloc:
 r = serde.from_bin<Rec>(data) !_: return false
 r.close()
 true

try_big65(s str) bool uses alloc:
 _ = serde.from_json<Big65>(s) !_: return false
 true

main() uses alloc io:
 use out = str.buf_new()
 // 1) Binary serde huge length prefix (0xffffffff) -> must fail eof (zero OOM!)
 huge_bin byte[8] = [0xff, 0xff, 0xff, 0xff, 0x41, 0x42, 0x43, 0x44]
 if try_from_bin(huge_bin[..]): out.push("serde_bin_huge_len;")

 // 2) Truncate valid binary payload at every offset
 use orig = Rec{{s=str.repeat("hi", 2) n=42}}
 use enc = serde.to_bin_buf(&orig)
 for cut..enc.len:
  if try_from_bin(enc[..cut]) {{ out.push("serde_bin_accepted_truncated;"); break }}

 // 3) Strict from_json on 65-field struct skips missing-field validation (std/serde.qq:269-271)
 if try_big65("{{}}"):
  out.push("serde_from_json_65fields_accepts_empty_object;")

 // 4) serde.eq on ?str.Buf returns false even when both are none (std/serde.qq:393)
 use o1 = OptBuf{{s=none}}
 use o2 = OptBuf{{s=none}}
 if !serde.eq(&o1, &o2):
  out.push("serde_eq_opt_strbuf_none_returns_false;")

 if out.len > 0:
  use msg = str.buf_new(); msg.push("BUG:"); msg.push(out.as_str()); puts(msg.as_str())
 else:
  puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="map_tombstone_saturation_10k",
            single_threaded=True,
            skip_interp=True,
            expected_severity="P0_HANG_DEADLOCK",
            code="""import std/map
import std/str
import std/vec

main() uses alloc io:
 // 1) U64Map tombstone churn: keep live set 12 keys while inserting & deleting 20,000 distinct keys!
 use um = map.u64_new()
 for i..12: um.set(i, i * 10)
 for step in 100..20100:
  um.set(step, step)
  if !um.remove(step) { puts("BUG:u64_remove_fail"); return }
 if um.len != 12 { puts("BUG:u64_len"); return }
 for i..12:
  v = um.get(i) else { puts("BUG:u64_missing"); return }
  if v != i * 10 { puts("BUG:u64_val"); return }
 for m in 50000..51000:
  if _ = um.get(m) { puts("BUG:u64_ghost"); return }

 // 2) StrMap tombstone churn: 10,000 insert + remove cycles
 use pool = vec.with_cap<str.Buf>(200)
 for i..200:
  b = str.buf_new(); b.push("key_"); b.push_u64(i); pool.push(b)
 use sm = map.str_new()
 trust:
  for i..10: sm.set(pool[i].as_str(), i)
  for round..50:
   for i in 10..200:
    sm.set(pool[i].as_str(), round * 1000 + i)
    if !sm.remove(pool[i].as_str()) { puts("BUG:str_remove_fail"); return }
  if sm.len != 10 { puts("BUG:str_len"); return }
  for i..10:
   v = sm.get(pool[i].as_str()) else { puts("BUG:str_missing"); return }
   if v != i { puts("BUG:str_val"); return }
  for i in 10..200:
   if _ = sm.get(pool[i].as_str()) { puts("BUG:str_ghost"); return }

 puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="vec_sort_by_non_swo_oob",
            single_threaded=True,
            timeout_s=2.0,
            expected_severity="P0_SOUNDNESS",
            code="""import std/vec
import std/str

main() uses alloc io:
 // 100% safe non-strict-weak-order comparator on len > 16 triggers unbounded
 // `while cmp(...) < 0: i++` inside trust block in std/vec.qq:157-163 -> OOB heap walk / infinite loop / trap:0xff!
 use v = vec.with_cap<uint>(32)
 for i..32: v.push(32 - i)
 v.sort_by(|_a, _b| -1)
 sum = 0
 for i..32: sum += v[i]
 if sum != 528:
  use m = str.buf_new(); m.push("BUG:vec_sort_by_oob_corrupted_sum="); m.push_u64(sum); puts(m.as_str())
 else:
  puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="vec_owner_lifecycle_stress",
            single_threaded=True,
            expected_severity="P0_SOUNDNESS",
            code="""import std/vec
import std/str

mut g_drops = 0
struct Probe:
 tag uint
Probe.close() uses state:
 g_drops++

main() uses alloc io state:
 // Exercise push, growth, set, swap_remove, pop, truncate, clear, retain on owning Probe
 if true:
  use v = vec.new<Probe>()
  for i..20: v.push(Probe{tag=i})
  v.set(0, Probe{tag=99})        // must drop old tag=0 (+1)
  p = v.swap_remove(1); p.close() // +1
  if q = v.pop(): q.close()       // +1
  v.truncate(10)                  // drops 8 (+8)
  v.retain(|x| (x.tag & 1) == 0)  // drops odd tags
  v.clear()                       // drops remaining
 // Total created = 21 -> g_drops MUST equal 21 (no leak, no double-close)
 if g_drops != 21:
  use m = str.buf_new(); m.push("BUG:vec_owner_drops="); m.push_u64(g_drops); m.push("_expected_21"); puts(m.as_str())
 else:
  puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="vec_zst_owner_leak",
            single_threaded=True,
            expected_severity="P0_SOUNDNESS",
            code="""import std/vec
import std/str

mut g_zst_drops = 0
struct ZstProbe:
 _dummy uint[0]
ZstProbe.close() uses state:
 g_zst_drops++

main() uses alloc io state:
 // Each pushed owner needs a close even though its slot takes no bytes.
 v = vec.new<ZstProbe>()
 v.push(ZstProbe{})
 v.push(ZstProbe{})
 v.push(ZstProbe{})
 v.close()
 if g_zst_drops != 3:
  use m = str.buf_new(); m.push("BUG:vec_zst_owner_leak_drops="); m.push_u64(g_zst_drops); m.push("_expected_3"); puts(m.as_str())
 else:
  puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="str_search_counts",
            code=r"""import std/str

// Track both overlapping offsets and the next start allowed by count.
_matches(h,q str) bool:
 first ?uint=none;last ?uint=none;next=0;n=0
 if q.len<=h.len:
  for i..h.len-q.len+1:
   if h[i..i+q.len]!=q: continue
   if first==none: first=i
   last=i
   if i>=next {n++;next=i+q.len}
 str.find(h,q)==first&&str.rfind(h,q)==last&&str.count(h,q)==n

main() uses io:
 // Exercise all eight-byte match masks, including zeroes followed by ones.
 b byte[71]
 for mask..256:
  size=8+mask%64
  for i..size: b[i]=((mask>>(i%8))&1) as byte
  h=b[..size] as str
  for q in ["\x00","\x01","\x00\x01\x00"]:
   if !_matches(h,q) {puts("BUG:byte matches");return}
  if size>16&&!_matches(h,h[1..17]) {puts("BUG:repeated matches");return}
 for q in ["\x00","a","\xc2\x80"]:
  if !_matches("a\x00\xc2\x80a\xc2\x80\x00\xc2\x80",q) {puts("BUG:high bytes");return}
 h="abaabaXababa"
 for i..h.len+1:
  for q in ["","a","aba","abaaba"]:
   if !_matches(h[..i],q) {puts("BUG:overlapping matches");return}
 puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="str_push_int_fmt_radix_and_utf8",
            single_threaded=True,
            expected_severity="P1_CORRUPTION",
            code="""import std/str

try_u64(s str) bool:
 _ = str.parse_u64(s) !_: return false
 true

try_i64(s str) bool:
 _ = str.parse_i64(s) !_: return false
 true

main() uses alloc io:
 use out = str.buf_new()
 // 1) str.Buf.push_int_fmt(42, 256) forwards width=256 raw into spec where kind = spec >> 8 (std/str.qq:297-313)
 // Silently formats decimal 42 as lowercase hex "2a" instead of decimal "42"!
 use b = str.buf_new()
 b.push_int_fmt(42, 256)
 if !str.ends_with(b.as_str(), "42"):
  out.push("push_int_fmt_width256_formatted_as="); out.push(str.trim(b.as_str())); out.push(";")

 // 2) Invalid UTF-8 sequences must ALL be rejected by str.is_utf8
 b_ff byte[1] = [0xff]
 b_ov byte[2] = [0xc0, 0xaf]
 b_sr byte[3] = [0xed, 0xa0, 0x80]
 b_tr byte[2] = [0xe2, 0x82]
 b_hi byte[4] = [0xf4, 0x90, 0x80, 0x80]
 if str.is_utf8(b_ff[..] as str) || str.is_utf8(b_ov[..] as str) || str.is_utf8(b_sr[..] as str) || str.is_utf8(b_tr[..] as str) || str.is_utf8(b_hi[..] as str):
  out.push("str_is_utf8_accepted_invalid;")

 // Check the RFC 3629 second-byte ranges around word boundaries.
 for off in [7,8,31,32,40]:
  row byte[45]
  for edge in [(0xc2,0x80,0xbf),(0xe0,0xa0,0xbf),(0xed,0x80,0x9f),(0xf0,0x90,0xbf),(0xf4,0x80,0x8f)]:
   lead,lo,hi=edge
   width=if lead<0xe0: 2 elif lead<0xf0: 3 else: 4
   row[off+1]=lead as byte
   row[off+3]=0x80
   row[off+4]=0xbf
   for c..256:
    row[off+2]=c as byte
    s=row[1..off+1+width] as str
    // The final byte stays in storage when the view ends one byte early.
    if str.is_utf8(s)!=(lo<=c<=hi)||str.is_utf8(s[..s.len-1]):
     puts("BUG:UTF-8 at word boundary")
     return

 // 3) parse_u64 / parse_i64 overflow & edge cases
 if try_u64("18446744073709551616"): out.push("u64_ovf;")
 if try_i64("-9223372036854775809"): out.push("i64_min_ovf;")
 if try_i64("9223372036854775808"): out.push("i64_max_ovf;")
 if try_u64(""): out.push("u64_empty;")
 if try_i64("-"): out.push("i64_dash;")

 if out.len > 0:
  use msg = str.buf_new(); msg.push("BUG:"); msg.push(out.as_str()); puts(msg.as_str())
 else:
  puts("OK")
""",
        ),
        TortureCase(
            group="serde_containers",
            name="str_ascii_search",
            code=r"""import std/str

main() uses io:
 // Each nine-byte window has eight starts. Only letters may ignore bit 5.
 hit=".......A{.......";miss=".......A[x{....."
 for i..8:
  if !str.contains_ignore_ascii(hit[i..i+9],"a{")||str.contains_ignore_ascii(miss[i..i+9],"a{"):
   puts("BUG:ASCII anchors");return
 // Only start 2 matches all three Bs. For n >= 64 the full slice reaches it through Two-Way.
 q byte[65];h byte[73]
 for n in [7,8,9,63,64,65]:
  for i..n: q[i]=if i<n-3: 'A' else: 'b'
  for i..n+8: h[i]=if i<n-1: 'a' elif i<n+2: 'B' else: '.'
  for start..2:
   if !str.contains_ignore_ascii(h[start..n+8],q[..n]) {puts("BUG:skipped ASCII match");return}
  h[n+1]='.'
  if str.contains_ignore_ascii(h[..n+8],q[..n]) {puts("BUG:partial ASCII match");return}
 puts("OK")
""",
        ),
    ]
