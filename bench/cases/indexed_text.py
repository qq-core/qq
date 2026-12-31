"""Indexed addresses keep the storage borrowed by the evaluated text view."""

from . import ALL_RT_INTERP_PROFILES, Case


_CUTOVER = ("--safety-cfg-cutover",)

CASES = [
    Case("indexed_text_str_mutation", "temporal", "check", "err:E130",
         """import std/str

observe(_p const *byte) {}

check(flag bool) uses alloc:
 b=str.buf_with_cap(16)
 b.push("abc")
 p=&(b as str)[if flag: 0 else: 1]
 b.push("d")
 observe(p)
""",
         check_flags=_CUTOVER, must_contain=("use of 'p' invalidated by mutation of 'b'",), selfhost_strict=True),
    Case("indexed_text_bytes_mutation", "temporal", "check", "err:E130",
         """import std/str

observe(_p const *byte) {}

check(flag bool) uses alloc:
 b=str.buf_with_cap(16)
 b.push("abc")
 v bytes=b[..]
 p=&v[if flag: 0 else: 1]
 b.push("d")
 observe(p)
""",
         check_flags=_CUTOVER, must_contain=("use of 'p' invalidated by mutation of 'b'",), selfhost_strict=True),
    Case("indexed_text_caller_backing", "temporal", "check", "pass",
         """import std/str

check(owner const *str.Buf) const *byte: &(owner as str)[0]
""",
         check_flags=_CUTOVER, selfhost_strict=True),
    Case("indexed_text_branch_and_read", "temporal", "run", "pass",
         """import std/str

sample(flag bool) byte uses alloc:
 b=str.buf_from("abcd")
 p=&(b as str)[if flag: 1 else: 2]
 v bytes=b[..]
 q=&v[if flag: 1 else: 2]
 assert(*p==*q)
 *p

main() uses alloc:
 assert(sample(true)=='b')
 assert(sample(false)=='c')
""", ALL_RT_INTERP_PROFILES, selfhost_strict=True),
]
