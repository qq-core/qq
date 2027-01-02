from . import ALL_RT_INTERP_PROFILES, Case

CASES = [
    Case(
        "inference_nested_arguments", "cap", "run", "pass",
        """keep<T>(value T) T: value
cascade<T>(x T) T: """ + "keep(" * 24 + "x" + "+x)" * 24 + """
main():
 a byte=3
 b f32=0.25
 assert(cascade(a)==75&&cascade(b)==6.25)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_void_array", "cap", "check", "err:E116",
        "empty(): _=0\nunused(): _=[empty()]\n", selfhost_strict=True,
    ),
    Case(
        "inference_optional_result", "cap", "run", "pass",
        """struct Box<T>: n T
enum Pick<T>: Left(T), Right
apply<T>(f Fn(T) T) Box<T>: Box<T>{f(7 as T)}
empty<T>() ?Box<T>: none
pick<T>() Pick<T>: .Right
id<T>(x T) T: x
choose(ok bool) ?Pick<byte>: if ok: pick() else: none
main():
 v ?Box<byte> = apply(|n|n)
 assert((v ?? Box<byte>{}).n==7)
 assert(choose(true)!=none&&choose(false)==none)
 lifted ? ?Box<byte> = empty()
 if inner=lifted: assert(inner==none)
 else: assert(false)
 absent ?Box<byte> = id(none)
 assert(absent==none)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_optional_result_conflict", "cap", "check", "err:E116",
        """struct Box<T>: n T
pack<T>(x T) Box<T>: Box<T>{x}
bad(x uint) ?Box<byte>: pack(x)
""", must_contain=("expected '?Box<byte>', got 'Box<uint>'",), selfhost_strict=True,
    ),
    Case(
        "inference_typed_init", "cap", "run", "pass",
        """mut g uint=id(wrap(make().n))
struct Item: n uint
make(): Item{17}
wrap<T>(x T): x
id<T>(x T): x
main() uses state: assert(g==17)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_global_forward_read", "cap", "check", "err:E105",
        """mut value uint=trust { get(item) }
mut item=make()
struct Item: n uint
make(): Item{17}
get<T>(x T): x.n
main() uses state { assert(value==0); assert(item.n==17) }
""", must_contain=("state",), selfhost_strict=True,
    ),
    Case(
        "inference_global_init", "cap", "run", "pass",
        """mut g=make()
struct Item: n uint
get<T>(x T): x.n
make(): Item{17}
main() uses state: assert(get(g)==17)
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_init_effect", "cap", "check", "err:E105",
        """mut g uint=_id(make())
make(): 17
_id<T>(v T) uint: _io(v)
_io(x uint) uint { puts("io"); x }
""", selfhost_strict=True,
    ),
    Case(
        "inference_extern_req", "cap", "check", "pass",
        """extern c() req ok(id(make()))
make(): 17
id<T>(x T): x
ok<T>(x T): x==17
""", selfhost_strict=True,
    ),
    Case(
        "inference_extern_body", "cap", "check", "err:E109",
        """extern c() req ok(make())
make(): 17
ok<T>(x T) bool: x.missing
""", selfhost_strict=True,
    ),
    Case(
        "inference_projection", "cap", "run", "pass",
        """struct Item: n uint
get<T>(x T): x.n
first<T>(x []T): x[0].n
field<T>(x T): x.0.n
main():
 assert(get(arr()[0])==7)
 assert(first(arr()[..])==7)
 assert(field((make(),1))==7)
 assert(nested()[0][0].n==7)
arr(): [make()]
nested(): [[make()]]
make(): Item{7}
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_tuple_arity", "cap", "check", "err:E116",
        "first<T>(x (T,uint)) T:\n a,_=x\n a\nmain():\n _=first((1 as byte,2,3))\n",
        must_contain=("'(uint, uint)', got '(byte, uint, uint)'",),
        selfhost_strict=True,
    ),
    Case(
        "inference_tuple_short_arity", "cap", "check", "err:E116",
        "first<T>(x (T,uint,uint)) T:\n a,_,_=x\n a\nmain():\n _=first((1 as byte,2))\n",
        must_contain=("'(uint, uint, uint)', got '(byte, uint)'",),
        selfhost_strict=True,
    ),
    Case(
        "inference_callback", "cap", "run", "pass",
        """struct Item: n uint
main():
 p=make
 assert(read(p)==17)
 assert(read(|| make())==17)
 assert(apply(|x| make())==17)
 base=16
 assert(apply(|x| Item{base+x})==17)
make(): build(empty)
empty(): _=0
build<T>(f fn() T) { _=f(); Item{17} }
read<T>(f fn() T): f().n
apply<T>(f Fn(uint) T): f(1).n
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_global_callback", "cap", "run", "pass",
        """struct Item: n uint
mut cb=empty
main() uses state: assert(read(make)==17)
make() uses state: build(cb)
empty(): _=0
build<T>(f fn() T) { _=f(); Item{17} }
read<T>(f fn() T): f().n
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True,
    ),
    Case(
        "inference_callback_cycle", "cap", "check", "pass",
        """struct Item: n uint
main(): assert(read(make)==17)
make(): build(a)
build<T>(f fn() T) { _=f(); Item{17} }
a(): if false: b()
b(): a()
read<T>(f fn() T): f().n
""", selfhost_strict=True,
    ),
    *[
        Case("inference_callback_mixed_" + form, "cap", "run", "pass",
             """struct Item: n uint
main(): assert(read(make)==17)
make(): build(empty)
empty(): """ + prefix + """run(make)
build<T>(f fn() T): Item{17}
run<T>(f fn() T): _=f()
read<T>(f fn() T): f().n
""", profiles=ALL_RT_INTERP_PROFILES, selfhost_strict=True)
        for form, prefix in (("tail", ""), ("return", "return "))
    ],
    Case(
        "inference_callback_void_field", "cap", "check", "err:E109",
        "main(): _=read(empty)\nempty(): _=0\nread<T>(f fn() T): f().n\n", selfhost_strict=True,
    ),
    Case(
        "inference_callback_effect", "cap", "check", "err:E105",
        """main(): _=read(make)
make() uses io { puts("io"); 17 }
read<T>(f fn() T): f()
""", selfhost_strict=True,
    ),
    Case(
        "inference_error_chain", "cap", "check", "err:E104",
        "bad() !other: e0()?\n" + "".join(f"!e{i}(): e{i+1}()?\n" for i in range(32)) + "!e32(): fail late\n",
        must_contain=("late",), selfhost_strict=True,
    ),
    *[
        Case(
            "inference_void_" + suffix, "cap", "check", "err:E116",
            f"empty(): _=0\nid<T>(x T) T: x\nunused(): _=id{args}(empty())\nmain(): _=0\n",
            selfhost_strict=True,
        )
        for suffix, args in [("inferred", ""), ("explicit", "<void>"), ("typed", "<uint>")]
    ],
    *[
        Case("inference_cycle_" + name, "cap", "check", "err:E116", code, selfhost_strict=True)
        for name, code in [
            ("self", "f(): [f()]\n"),
            ("pair", "f(): (1,g())\ng(): f()\n"),
            ("global", "mut g=f()\nf() uses state: [g]\n"),
        ]
    ],
]
