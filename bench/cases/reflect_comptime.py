"""Compile-time generic guards and the diagnostics at their call sites."""
from .reflection import _check, _run


CASES = [
    _run("comptime_error_dead_branch_pass", """import std/str
copy_ok<T>(x T) T:
 if T.has_close: comptime_error("owning type rejected")
 x
main() uses alloc:
 assert(copy_ok(42) == 42)
 assert(copy_ok("ok") == "ok")
 b = str.buf_from("alive")
 assert(b.len == 5)
 if uint.has_close: comptime_error("never fires")
"""),
    _check("comptime_error_live_generic_e116", "err:E116", """import std/str
copy_ok<T>(x T) T:
 if T.has_close: comptime_error("owning type rejected")
 x
main() uses alloc:
 _ = copy_ok(str.buf_from("nope"))
""", must_contain=("owning type rejected", ".qq:6:6:")),
    _check("comptime_error_const_msg_e116", "err:E116", """const BAD = "const comptime failure"
fail_it<T>():
 if T.kind == "str": comptime_error(BAD)
main():
 fail_it<str>()
""", must_contain=("const comptime failure", ".qq:5:2:")),
    _check("comptime_error_type_name_msg_e116", "err:E116", """fail_ty<T>():
 if !T.is_int: comptime_error(T.name)
main():
 fail_ty<str>()
""", must_contain=("str", ".qq:4:2:")),
    _check("comptime_error_value_property_e116", "err:E116", """main():
 comptime_error(int.name)
 _ = missing_after_error
""", must_contain=("int", ".qq:2:2:"), must_not_contain_re="missing_after_error|E108"),
    _check("comptime_error_if_expr_diverge_e116", "err:E116", """import std/str
pick<T>(v T) T:
 out = if T.has_close: comptime_error("no owning pick") else: v
 out
main() uses alloc:
 _ = pick(str.buf_from("x"))
""", must_contain=("no owning pick", ".qq:6:6:")),
    _check("comptime_error_nested_caller_site_e116", "err:E116", """import std/str
inner<T>(x T) T:
 if T.has_close: comptime_error("nested owner rejected")
 x
outer<T>(x T) T: inner(x)
main() uses alloc:
 _ = outer(str.buf_from("z"))
""", must_contain=("nested owner rejected", ".qq:7:6:")),
    _check("comptime_error_nonconst_e124", "err:E124", """bad(msg str):
 comptime_error(msg)
""", must_contain=("compile-time constant 'str'",)),
    _check("comptime_error_arity_e111", "err:E111", """bad():
 comptime_error()
"""),
    _check("comptime_error_map_get_owner_e116", "err:E116", """import std/map
import std/str
main() uses alloc:
 m = map.new<str, Buf>()
 _ = m.get("a")
""", must_contain=("Map.get", "get_ref", ".qq:5:6:")),
    *[
        _check(f"comptime_error_map_{op}_owner_key_e116", "err:E116", f"""import std/map
enum Key: A,B
Key.close() {{}}
main() uses alloc:
 m = map.new_fast<Key,uint>()
 {call}
""", must_contain=(message, "non-owning key", f".qq:6:{col}:"), must_not_contain_re="E123")
        for op, call, message, col in (
            *((op, f"_ = m.{op}(Key.A)", "Map lookup", 6) for op in ("get", "get_ref", "get_mut", "has")),
            ("remove", "_ = m.remove(Key.A)", "Map.remove", 6),
            ("reserve", "m.reserve(16)", "Map growth", 2),
            ("insert", "m.set(Key.A,42)", "Map insertion", 2),
        )
    ],
    _check("comptime_error_map_clone_owner_e116", "err:E116", """import std/map
import std/str
main() uses alloc:
 m = map.new<uint, Buf>()
 _ = m.clone()
""", must_contain=("Map.clone", ".qq:5:6:")),
    _check("comptime_error_map_iter_owner_e116", "err:E116", """import std/map
import std/str
main() uses alloc:
 m = map.new<uint, Buf>()
 _ = m.iter()
""", must_contain=("Map.iter", "iter_ref", ".qq:5:6:")),
    _check("comptime_error_owned_map_get_owner_e116", "err:E116", """import std/owned_map
import std/str
main() uses alloc:
 m = owned_map.new<Buf>()
 _ = m.get("a")
""", must_contain=("OwnedStrMap.get", "get_ref", ".qq:5:6:")),
    _check("comptime_error_owned_map_clone_owner_e116", "err:E116", """import std/owned_map
import std/str
main() uses alloc:
 m = owned_map.new<Buf>()
 _ = m.clone()
""", must_contain=("OwnedStrMap.clone", ".qq:5:6:")),
    _check("comptime_error_iter_items_owner_e116", "err:E116", """import std/iter
import std/str
main() uses alloc:
 xs Vec<Buf> = [str.buf_from("a")]
 _ = iter.items(xs[..])
""", must_contain=("iter.items", "iter.refs", ".qq:5:6:")),
    _check("comptime_error_mem_copy_within_str_e116", "err:E116", """import std/mem
main():
 a str[2] = ["a", "b"]
 mem.copy_within(a[..], 0, 1, 1)
""", must_contain=("mem.copy_within", ".qq:4:2:")),
    *[
        _check(f"comptime_error_deque_{method}_owner_e116", "err:E116", f"""import std/collections
import std/str
main() uses alloc:
 d = collections.deque_new<Buf>()
 _ = d.{method}({args})
""", must_contain=(f"Deque.{method}", "owning", ".qq:5:6:"))
        for method, args in (("front", ""), ("back", ""), ("get", "0"), ("to_vec", ""), ("iter", ""))
    ],
    _check("comptime_error_heap_owner_e116", "err:E116", """import std/collections
import std/str
less(a, b Buf) bool uses alloc: a.len < b.len
main() uses alloc:
 h = collections.heap_new<Buf>(less)
 _ = h
""", must_contain=("Heap", "owning", ".qq:5:6:")),
    _check("comptime_error_vec_zeros_str_e116", "err:E116", """import std/vec
main() uses alloc:
 _ = vec.zeros<str>(4)
""", must_contain=("vec.zeros", "vec.filled(n, value)", ".qq:3:6:")),
    _check("comptime_error_vec_zeros_owner_e116", "err:E116", """import std/str
import std/vec
main() uses alloc:
 _ = vec.zeros<Buf>(4)
""", must_contain=("vec.zeros", "vec.with_cap", "push each value", ".qq:4:6:")),
    _check("comptime_error_vec_filled_owner_e116", "err:E116", """import std/str
import std/vec
main() uses alloc:
 _ = vec.filled<Buf>(2, str.buf_from("a"))
""", must_contain=("Vec.filled", ".qq:4:6:")),
    _check("comptime_error_vec_get_owner_e116", "err:E116", """import std/str
import std/vec
struct Row: text str.Buf
main() uses alloc:
 rows=vec.new<Row>()
 rows.push(Row{str.buf_from("saved")})
 _=rows.get(0)
""", must_contain=("Vec.get cannot copy", "'ref(i)'", "'at(i)'", ".qq:7:4:"),
           must_not_contain_re=r"error\[E123\]|std/vec\.qq:[0-9]+:[0-9]+: error"),
    _check("comptime_error_vec_last_owner_e116", "err:E116", """import std/str
import std/vec
main() uses alloc:
 xs=vec.new<?str.Buf>()
 _=xs.last()
""", must_contain=("Vec.last cannot copy", "'pop()'", "'len>0'", "'ref(len-1)'", ".qq:5:4:"),
           must_not_contain_re=r"error\[E123\]|std/vec\.qq:[0-9]+:[0-9]+: error"),
    _check("comptime_error_vec_extend_slice_owner_e116", "err:E116", """import std/str
import std/vec
main() uses alloc:
 a Vec<Buf> = []
 b Vec<Buf> = []
 a.extend_slice(b[..])
""", must_contain=("Vec.extend_slice", ".qq:6:2:")),
    _check("comptime_error_multistmt_block_e116", "err:E116", """probe<T>(v T) uint:
 if T.kind == "str":
  comptime_error("bad str")
  _ = missing_inner_should_be_pruned
 _ = missing_outer_should_be_pruned
 0
main():
 _ = probe("hi")
""", must_contain=("bad str", ".qq:8:6:"),
           must_not_contain_re="missing_inner_should_be_pruned|missing_outer_should_be_pruned|E108"),
    _check("binding_shadow_index", "err:E116", """struct Row: x uint
main():
 for i,f in Row.fields:
  for i in Row.fields:
   if i==0: assert(true)
""", must_contain=("reflection field variable 'i'", ".qq:5:7:")),
    _check("binding_shadow_field", "err:E109", """struct Row: x uint
main():
 for f in Row.fields:
  for f,g in Row.fields:
   _=f.index
""", must_contain=("type 'uint'", "'index'", ".qq:5:8:")),
    _run("comptime_error_shadowed_fn", """comptime_error(s str): _ = s.len
probe<T>() uint:
 n = 0
 if T.kind == "str":
  comptime_error("abc")
  n += 10
 n
main():
 assert(probe<str>() == 10)
"""),
    _run("comptime_error_shadowed_method", """struct Box: n uint
Box.comptime_error(s str): n += s.len
Box.bump<T>():
 if T.kind == "str":
  comptime_error("ab")
  n += 100
main():
 b = Box{0}
 b.bump<str>()
 assert(b.n == 102)
"""),
    _run("comptime_error_shadowed_import", """import ce_mod.*
probe<T>() uint:
 n = 0
 if T.kind == "str":
  comptime_error("abcd")
  n += 7
 n
main():
 assert(probe<str>() == 7)
""", extra_files=(("ce_mod.qq", "comptime_error(s str): _ = s.len\n"),)),
    _run("catch_field_bindings", """struct Pair: x,y uint
read() uint!missing(uint): fail missing(7)
sum<T>() uint:
 n=0
 for i,f in T.fields:
  n+=read() catch { missing(i): i }
  n+=read() catch { missing(f): f }
  n+=i+f.name.len
 n
main(): assert(sum<Pair>()==31)
"""),
    _run("catch_comptime_error_binding", """process(s str) {}
read() uint!missing(fn(str)): fail missing(process)
run<T>() uint:
 n=0
 _=read() catch { missing(comptime_error): {
  if T.is_int: {
   n+=3
   comptime_error("ok")
  }
  n+=5
  0
 } }
 n
main(): assert(run<uint>()==8)
"""),
    _run("comptime_error_shadowed_local", """size(s str) uint: s.len
probe<T>() uint:
 n = if T.is_int:
  comptime_error fn(str) uint = size
  comptime_error("value")
 else: 0
 if T.is_int:
  comptime_error = size
  match T.kind:
   "int": comptime_error("nested")
   _: 0
 n + 2
main():
 assert(probe<int>() == 7)
"""),
    _run("comptime_error_with_field", """struct Hooks: comptime_error fn(str) uint
size(s str) uint: s.len
probe<T>(h Hooks) uint:
 n = if T.is_int:
  with h
  comptime_error("value")
 else: 0
 if T.is_int:
  with h
  comptime_error("call")
  n += 2
 n
check<T>(use h Hooks) uint:
 if T.is_int: comptime_error("call")
 7
main():
 h = Hooks{size}
 assert(probe<int>(h) == 7)
 assert(check<int>(h) == 7)
"""),
    _check("comptime_error_with_scope", "err:E116", """struct Hooks: comptime_error fn(str) uint
struct Data: n uint
size(s str) uint: s.len
main():
 if int.is_int:
  with Hooks{size}
  comptime_error("local")
 with Data{1}
 comptime_error("outside")
 _ = missing_after_error
""", must_contain=("outside", ".qq:9:2:"), must_not_contain_re="missing_after_error|E108"),
    _check("comptime_error_with_tail", "err:E116", """struct Data: n uint
main():
 with Data{1}
 x uint=if int.is_int:
  comptime_error("outside")
 else: 0
 _=missing_after_error
""", must_contain=("outside", ".qq:5:3:"), must_not_contain_re="must produce a value|missing_after_error|E108"),
    _check("comptime_error_after_shadow", "err:E116", """show(s str): _ = s.len
main():
 if int.is_int:
  comptime_error = show
  comptime_error("local")
 comptime_error("outside")
 _ = missing_after_error
""", must_contain=("outside", ".qq:6:2:"), must_not_contain_re="missing_after_error|E108"),
    _run("comptime_error_vec_sort_by_key_str_ok", """import std/vec
main() uses alloc:
 v = vec.new<(str, int)>()
 v.push(("z", 1)); v.push(("a", 2)); v.push(("m", 3))
 v.sort_by_key(|p| p.0)
 assert(v[0].0 == "a" && v[1].0 == "m" && v[2].0 == "z")
"""),
    _check("comptime_error_vec_sort_by_key_bad_e116", "err:E116", """import std/vec
struct Tag: id uint
main() uses alloc:
 v = vec.new<Tag>()
 v.sort_by_key(|p| *p)
""", must_contain=("Vec.sort_by_key", ".qq:5:2:")),
    _check("comptime_error_vec_sort_bad_e116", "err:E116", """import std/vec
struct Tag: id uint
main() uses alloc:
 v = vec.new<Tag>()
 v.sort()
""", must_contain=("Vec.sort", ".qq:5:2:")),
    *[
        _check(f"comptime_error_serde_{mode}_buf_e116", "err:E116", f"""import std/serde_view as sv
import std/str
main() int uses alloc:
 v = str.buf_new()
 _ = sv.encode_{mode}_buf(&v) !badtype: return 1
 0
""", must_contain=(f"encode_{mode} requires a record", ".qq:5:6:"), must_not_contain_re="E105")
        for mode in ("patch", "sparse")
    ],
    _run("constant_generic_operands", """\
import frames
enum Choice<T>:
 empty
 data(T)
WIDTH = frames.Frame<u16,u32>.size
ALIGNMENT = alignof(frames.Frame<u16,u32>)
MEMBERS = Choice<u16>.variant_count
storage<T>(data byte[sizeof(frames.Frame<T,u16>)]) uint: data.len
main():
 a byte[4]
 b byte[16]
 assert(WIDTH==8&&ALIGNMENT==4&&MEMBERS==2)
 assert(storage<u16>(a)==4&&storage<u64>(b)==16)
""", extra_files=(("frames.qq", "struct Frame<A,B>: first A, second B\n"),)),
    _check("constant_generic_function_operand", "err:E124", """\
inc<T>(n T) T: n
WIDTH = sizeof(inc<u32>)
main(): assert(true)
"""),
    _check("constant_private_generic_operand", "err:E113", """\
import frames
WIDTH = sizeof(frames._Narrow<u32>)
main(): assert(true)
""", extra_files=(("frames.qq", "struct _Narrow<T>: value T\n"),)),
]
