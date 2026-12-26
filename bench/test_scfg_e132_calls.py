"""Paired E132 controls for the argument checks in test_scfg_e132_fields."""


def byte_windows():
    imports = """import std/str
import std/bytes
"""
    local = imports + "f(s str):\n dst byte[16]\n"
    named = " _=bytes.copy_slice(src=s[..],dst=dst[..])\n"
    yield "named_copy", local + named + " bytes.copy_slice(src=s[1..],dst=dst[1..])\n", False
    yield "named_alias", local + named + " bytes.copy_slice(src=dst[..],dst=dst[1..])\n", (2, ("E122", 2))
    tail = " bytes.copy_slice(dst[1..],s[1..])\n"
    yield "mem_copy", local.replace("):", ") uses mem:") + named + tail, True
    yield "loop_copy", local + " for i..2:\n " + tail, False
    yield "packed_buffer", imports + """struct Packed: dst *str.Buf,src str
bridge(x Packed): fill(x.dst,x.src)
g(a *str.Buf):
 x=Packed{a ""}
 x.src=a.as_str()
 bridge(x)
fill(dst *str.Buf,s str):
 _=bytes.copy_slice(dst[..],s[..])
 bytes.copy_slice(dst[1..],s[..])
""", True

    fixed = imports + """f(s str):
 a byte[8]
 mid=s[1..]
 part=mid[1..]
 _=bytes.copy_slice(a[..],s)
"""
    yield "fixed_copy", fixed + " bytes.copy_slice(a[1..],part)\n", False
    yield "fixed_const", fixed.replace("s str", "s const []byte") + " bytes.copy_slice(a[1..],s[1..])\n", False
    yield "fixed_rebound", fixed + " part=a[..] as str\n bytes.copy_slice(a[1..],part)\n", (2, ("E122", 2))
    yield "fixed_addr", imports + """set(p *str,t str): *p=t
f(s str):
 a byte[8]
 part=s[..]
 _=bytes.copy_slice(a[..],s)
 set(&part,a[..] as str)
 bytes.copy_slice(a[1..],part)
""", (2, ("E122", 2))
    yield "nested_copy", fixed + " bytes.copy_slice(a[1..],s[1..][1..])\n", False
    yield "nested_alias", fixed + " bytes.copy_slice(a[1..],a[1..][1..])\n", (2, ("E122", 2))
    typed = fixed.replace("part=", "part str=")
    yield "fixed_typed", typed + " bytes.copy_slice(a[1..],part)\n", False
    full = typed.replace("mid[1..]", "s")
    yield "fixed_named", full + " bytes.copy_slice(a[1..],part)\n", False
    yield "named_rebound", full + " part=a[..] as str\n bytes.copy_slice(a[1..],part)\n", (2, ("E122", 2))
    # Generic calls can lower to different numbers of operations in the two compilers.
    before = "map<T>(x T) T: x\nf(s str):\n dst byte[16]\n" + " _=(map<byte>)(1)\n" * 180
    yield "copy_after_calls", imports + before + named + tail, False
    alias = typed.replace("mid[1..]", "a[..] as str")
    yield "typed_alias", alias + " bytes.copy_slice(a[1..],part)\n", (2, ("E122", 2))
    bounds = imports + """idx(a bytes) uint { a[0]=1; 0 }
f(s str):
 a byte[8]
 _=bytes.copy_slice(a[..],s)
 bytes.copy_slice(a[..],s[idx(a[..])..])
"""
    yield "bound_write", bounds, True
    deep = "idx(a[..])" + "+0" * 18
    yield "deep_bound_write", bounds.replace("idx(a[..])", deep), True
    yield "dest_bound_write", bounds.replace("a[..],s[idx(a[..])..]", f"a[{deep}..],s"), True
    upper = bounds.replace("s[idx(a[..])..]", "s[..s.len][1..]")
    yield "upper_read", upper, False
    yield "upper_write", upper.replace("s[..s.len]", f"s[..{deep}]"), True
    copier = imports + """peek(dst bytes,src const []byte) uint:
 n=dst.len
 n min=src.len
 trust { if n>0&&dst.ptr!=src.ptr: memcpy(dst.ptr,src.ptr,n) }
 n
f(s str):
 a byte[16]
 _=bytes.copy_slice(a[..],s)
 peek(a[..],s)
"""
    yield "copy_body", copier, False
    yield "reverse_lengths", copier.replace("dst.len", "src.len").replace("min=src.len", "min=dst.len"), False
    yield "large_count", copier.replace("min=", "max="), True
    yield "changed_count", copier.replace("src.ptr,n)", "src.ptr,n+1)"), True
    yield "raw_out", copier.replace("n=dst.len", "n=trust { (*(dst.ptr as *str)).len }"), True
    generic = copier.split("f(s str):")[0].replace("peek(", "peek<T>(").replace("[]byte", "[]T")
    generic += "f(s str):\n dst byte[16]\n _=(peek<byte>)(dst[..],s[..])\n"
    yield "generic_copy", generic + " (peek<byte>)(dst[1..],s[1..])\n", False
    yield "generic_overlap", generic + " (peek<byte>)(dst[1..],dst[..])\n", (2, ("E122", 2))
