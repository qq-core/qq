"""Check pointer projections in local and imported declarations."""
from __future__ import annotations


def check(old, new, denied, pure, run, require):
    # Check each source separately so one operation cannot mask another.
    for source in (
        "step<T>(p *T): _=1+p",
        "_distance(p,q *int) int: p-q",
        "_offset(x []*byte): _=x[0]+1",
        "_offset(p **byte): _=(*p)+1",
        "_offset(p ?*byte):\n if q=p: _=q+1",
        "_offset(f Fn() *byte): _=f()+1",
        "_offset(flag bool,p,q *byte):\n r=if flag: p else: q\n _=r+1",
        "get(p *byte) *byte: p\n_offset(p *byte): _=get(p)+1",
        "_shift(p *byte):\n a=p\n b=a\n b+=1",
        "_step(x int):\n q=&x\n q++",
        "struct Row: data *byte\n_step(r Row): _=r.data+1",
        "struct Row<T>: data T\n_step(r Row<*byte>): _=r.data+1",
        "struct Row: data *byte\nRow._step(): _=self.data+1",
        "get<T>(): _=0 as *byte",
        "_value(n int) *byte: uint(n) as *byte",
        'LABEL="label"\n_raw(): _=LABEL.ptr',
        "_other(p *uint) *byte: p as *byte",
        "_raw(x const []byte):\n y=x[1..]\n _=y.ptr",
        "_raw(x str): _=x.ptr",
        "_raw():\n x byte[4]\n _=x.ptr",
    ):
        denied(old, new, source + "\n", "mem")

    pure(old, new, """struct Row: ptr uint
read(p *byte) byte: *p
convert(p *byte) const *u8: p as const *u8
nested(p **int) **i64: p as **i64
same(p,q *int) bool: p==q
sum(p *int) int: *p+1
other(p *uint) uint: p as uint
size(r Row) uint:
 n=r.ptr
 n++
 n-1
""")

    # The return type belongs to the interface even before an implementation is chosen.
    for kind, expr in (("*byte", "x.get()[0]"), ("*byte", "x.get()+1"), ("str", "x.get().ptr")):
        denied(old, new, f"iface View: get() {kind}\n_read(x View): _={expr}\n", "mem")
    pure(None, new, "iface View: get() *byte\n_read(x View) byte: *x.get()\n")

    # A copied pointer keeps the pointee's qualifier, as does an opened field.
    for source in (
        "struct Box: n byte\n_read(p const *Box):\n with p\n _=(&n) as *byte\n",
        "struct Box: n byte\n_read(use p const *Box): _=(&n) as *byte\n",
        "_read(s const []byte):\n p=&s[0]\n _=(&*p) as *byte\n",
    ):
        denied(old, new, source, "mem")
        pure(None, new, source.replace("const ", ""))

    # Keep the operation fixed while changing the inferred result type.
    for source in (
        "_probe(x *byte): _=(none ?? x)+1",
        "struct Box<T>: value T\nBox<V>.get<T>(x T) T: x\n_probe(b Box<bool>,x *byte): _=b.get(x)+1",
        "struct Box<T>: value T\nstruct Wrap<V>: b Box<V>\nWrap<W>.get(): b.value\n_probe(w Wrap<*byte>): _=w.get()+1",
        ("struct Box<T>: value T\nwrap<T>(x T) Box<T>: Box<T>{x}\n"
         "_probe(x *byte): _=later(x).value+1\nlater(x *byte): wrap(last(x))\nlast(x *byte): x"),
        "apply<T>(f Fn() T) T: f()\n_probe(x *byte): _=apply(||x)+1",
        "apply<T,U>(f Fn(T) U,x T) U: f(x)\n_probe(x *byte): _=apply(|a|a,x)+1",
    ):
        denied(None, new, source + "\n", "mem")
        pure(None, new, source.replace("*byte", "uint") + "\n")

    # The inferred Box<T> belongs to wrap. Its T need not match the parameter of choose.
    decl = ("struct Box<T>: value T\nwrap<T>(x T) Box<T>: Box<T>{x}\n"
            "choose<T>(b Box<T>,x @): wrap(x)\n_probe(b Box<%>,x @): _=choose(b,x).value+1\n")
    denied(None, new, decl.replace("@", "*byte").replace("%", "uint"), "mem")
    pure(None, new, decl.replace("@", "uint").replace("%", "*byte"))

    # A method called on self can still refer to the enclosing record's parameters.
    folded = ("struct Box<A>: value A\nstruct Wrap<X>: value X\nwrap<T>(x T) Wrap<T>: Wrap<T>{x}\n"
              "Box<U>.get<T>(x T): wrap(value)\nBox<V>.forward(): get(true)\n"
              "_probe(b Box<*byte>): _=b.forward().value+1\n")
    denied(None, new, folded, "mem")
    pure(None, new, folded.replace("*byte", "uint"))

    # Only the concrete call determines the alignment of this packed field.
    packed_call = ("struct Box<T>: value T\npacked struct Row<T>: tag byte, b Box<T>\n"
                   "Row<V>._probe(): _=&self.b.value\n_seed(r Row<uint>): r._probe()\n")
    denied(None, new, packed_call, "mem")
    pure(None, new, packed_call.replace("Row<uint>", "Row<byte>"))

    for prefix, expr, control in (
        ("_r(p *byte):\n q=&p\n _=", "(*q)+1", "**q+1"),
        ("_r(p *byte): _=(*(&p)) as ", "*uint", "*byte"),
        ("struct Box: n byte\n_r(s []Box):\n with s[0]\n _=(&n) as ", "*byte", "const *byte"),
    ):
        denied(None, new, prefix + expr + "\n", "mem")
        pure(None, new, prefix + control + "\n")

    # These operations use a type from a different parser arena.
    def imported(helper, body, want, facade=""):
        rc, data = run(new, f"import helper\n{body}\n", "mem", True, "mem", helper, facade)
        require(rc == 0 and data["pkgs"][0]["uses"] == want, (body, helper, rc, data))

    def memory(source, want):
        if want == "mem":
            denied(None, new, source, want)
        else:
            pure(None, new, source)

    pointer = "get(s []byte) *byte: &s[0]\n"
    # A generic body uses only the type arguments that reach the operation.
    step = "_step<T>(x T) T: x+1\n"
    for helper, want in ((pointer, "mem"), ("get(s []byte) uint: s.len\n", "pure")):
        imported(helper, step + "_relay<U>(x U) U: _step(x)\n_r(s []byte): _=_relay(helper.get(s))", want)
        imported(helper, "_shift<T>(x T):\n y=x\n y+=1\n_r(s []byte): _shift(helper.get(s))", want)
    imported(pointer, "_step<T,U>(x T,y U) T: x+1\n_r(s []byte): _=_step(s.len,helper.get(s))", "pure")

    denied(None, new, step + "_r(): _=_step<*byte>\n", "mem")
    pure(None, new, step + "_r(): _=_step<uint>\n")

    # Each method binds its own receiver, even when both refer to the same field.
    cell = "struct Cell<A>: item A\n"
    wrapper = "struct Box<A>: value A\nBox<U>._bump(): _=_step(value.item)\nBox<V>._other(): _=value\n"
    wrapper += "_forward<T>(b T): b._bump()\n"
    for used, unused, want in (("*byte", "uint", "mem"), ("uint", "*byte", "pure")):
        calls = f"_r(b Box<Cell<{used}>>,c Box<Cell<{unused}>>):\n _forward(b)\n c._other()\n"
        memory(step + cell + wrapper + calls, want)
        helper = cell + "Cell<A>.load() A: item\n"
        imported(helper, f"_use<T>(b T): _=b.load()+1\n_r(b helper.Cell<{used}>): _use(b)", want)

    # A second receiver takes the same method name but does no arithmetic.
    pair = "struct A: k byte\nstruct B: k byte\nA._visit<V>(x V): _=x+1\nB._visit<W>(x W): _=x\n"
    pair += "_relay<T,U>(b T,x U): b._visit(x)\n_r(a A,b B,n uint,p *byte):\n"
    pure(None, new, pair + " _relay(a,n)\n _relay(b,p)\n")
    denied(None, new, pair + " _relay(a,p)\n _relay(b,n)\n", "mem")

    # Rematch nested parameters once the forwarding expression has a type.
    inner = "_inner<T>(p *T): _=*p+1\n_relay<U>(x U): _inner(x)\n"
    pure(None, new, inner + "_r(p *uint): _relay(p)\n")
    denied(None, new, inner + "_r(p **uint): _relay(p)\n", "mem")
    inner = "_inner<T>(p []T): _=p[0]+1\n_relay<U>(x U): _inner(x)\n"
    denied(None, new, inner + "_r(p []*uint): _relay(p)\n", "mem")

    # Method parameters and receiver parameters belong to the same call.
    both = step + "struct Box<A>: item A\nBox<V>._go<W>(x W): _=_step(item)\n"
    both += "_forward<A,B>(b Box<A>,k B): b._go(k)\n"
    host = "struct Host: n uint\nHost._go<V>(x V): _=x+1\n"
    for ty, want in (("*byte", "mem"), ("uint", "pure")):
        inner = "Box<R>._call(k uint): self._go(k)\n"
        cases = (
            both + inner + f"_r(b Box<{ty}>,k uint): b._call(k)\n",
            both + f"_r(b Box<{ty}>,c Box<uint>,k uint):\n _forward(c,k)\n _forward(b,k)\n",
            "_go<T>(p *T): _=*p+1\n_f<U>(x U): _go(&x)\n" + f"_r(x {ty}): _f(x)\n",
            "_go<T>(p [1]T): _=p[0]+1\n_f<U>(x U): _go([x])\n" + f"_r(x {ty}): _f(x)\n",
            "_go<T>(p T): _=*p[0]+1\n_f<U>(x U): _go([&x])\n" + f"_r(x {ty}): _f(x)\n",
            "_go<T>(p T): _=p[0]+1\n_f<U>(x U): _go(x[..])\n" + f"_r(x [1]{ty}): _f(x)\n",
            "_go<T>(x T,k uint):\n _=x+1\n if k!=0: _go<uint>(k,k-1)\n" + f"_r(x {ty}): _go(x,1)\n",
            host + cell + "_f<T,U>(a T,b U): a._go(b.item)\n" + f"_r(a Host,b Cell<{ty}>): _f(a,b)\n",
        )
        for case in cases:
            memory(case, want)
        relay = "_f<T,U>(c T,x U): c.item._go(x)\n"
        imported(cell, host + relay + f"_r(c helper.Cell<Host>,x {ty}): _f(c,x)", want)
        nested = "_f<T,U>(a T,c U): a._go(c.item.item)\n"
        imported(cell, host + nested + f"_r(a Host,c helper.Cell<helper.Cell<{ty}>>): _f(a,c)", want)

        method = "struct Box<A>: item A\nBox<A>.pick<V>(x V) A: item\n"
        call = "_f<R,V>(b R,x V): _=b.pick([x])+1\n"
        other = "*byte" if ty == "uint" else "uint"
        imported(method, call + f"_r(b helper.Box<{ty}>,x {other}): _f(b,x)", want)

    # The return type is concrete even when the caller shadows its name.
    shadow = "_num<V>(y V) uint: 7\n_wrap<uint>(x uint): _=_step(_num(x))\n"
    pure(None, new, step + shadow + "_r(x *byte): _wrap(x)\n")

    # A package scan runs before type checking. An invalid receiver list
    # must not be used to index the type arguments of its caller.
    broken = "struct Box<X,Y>: item X\nBox<X,Y>._call(): _go()\nBox<U>._go(): _=item+1\n"
    pure(None, new, broken + "_r(b Box<*byte,uint>): b._call()\n", compile_check=False)

    # Methods sharing the declared receiver parameters still have distinct bodies.
    separate = "struct Box<T>: item T\nBox._read(): _=item+1\nBox._skip(): _=item\n"
    pure(None, new, separate + "_r(a Box<uint>,b Box<*byte>):\n a._read()\n b._skip()\n")

    enum = "enum Wrap<A>: Val(A),Nil\n"
    select = "_go<T>(c T):\n w,_=c\n match w:\n  .Val(x): _=x+1\n  .Nil: _=0\n"
    select += "_relay<S>(p S): _go((Wrap.Val(p),1))\n"
    nested = "_go<T>(xs T):\n for a in xs:\n  match a:\n   .Val(pair):\n    x,_=pair\n"
    nested += "    if p=x: _=p+1\n   .Nil: _=0\n"
    for ty, want in (("*byte", "mem"), ("uint", "pure")):
        cases = (
            # A second projection can outlive the first inferred result.
            "_pick<T>(x T):\n y,_=_later(x)\n y\n"
            + f"_pack<V>(tag V,p ({ty},uint)): (_mid(p),tag)\n"
            + f"_r(p ({ty},uint)):\n a,_=_pack(0,p)\n _=a+1\n"
            + f"_mid(p ({ty},uint)): _pick(p)\n_later<S>(x S): x\n",
            host + "struct Box<W>: item W\nBox<W>._wrap<X>(x X): item._go(x)\n"
            + f"_r(b Box<Host>,p {ty}): b._wrap(p)\n",
            cell + "_go<T>(c T,b bool):\n x=if b: return else: c.item\n _=x+1\n"
            + f"_r(c Cell<{ty}>): _go(c,true)\n",
            cell + "_go<T>(c T): _=(none ?? c.item)+1\n" + f"_r(c Cell<{ty}>): _go(c)\n",
            enum + select + f"_r(p {ty}): _relay(p)\n",
            enum + nested + f"_r(xs [1]Wrap<(?{ty},uint)>): _go(xs)\n",
            "_pick<T>(x T):\n y,_=x\n y\n_relay<S>(x S): _pick(x)\n"
            + f"_r(x ({ty},uint)): _=_relay(x)+1\n",
        )
        for case in cases:
            memory(case, want)

    # A later receiver rename cannot change the meaning of an inferred result.
    owner = cell + "struct Box<T>: item T\nBox._get(): item.item\nBox<Z>._other(): _=item\n"
    factory = "import std/vec\n_step<V>(xs Vec<V>): _=xs[0]+1\n_relay<S>(x S): _step(vec.filled(1,x))\n"
    holder = "struct Pair<A>: item A\nPair<X>.get() X: item\nmake<A>(a A) Pair<A>: Pair<A>{a}\n"
    method = cell + "Cell<C>._step(): _=item+1\n_step<T>(x T): x.item._step()\n"
    for ty, want in (("*byte", "mem"), ("uint", "pure")):
        imported(holder, method + f"_r(a Cell<{ty}>): _step(helper.make(a))", want)
        for kind in ("fn", "Fn"):
            use = f"_r(x helper.Pair<{kind}() helper.Pair<{ty}>>): _step(x)"
            imported(holder, "_step<T>(x T): _=x.item().get()+1\n" + use, want)
        for body in (owner + f"_r(b Box<Cell<{ty}>>): _=b._get()+1", factory + f"_r(x {ty}): _relay(x)"):
            memory(body, want)

    # A public import preserves the SDK type. The last explicit module alias wins.
    local = "struct Vec<T>: item T\n"
    sdk = "pub import std/vec: Vec\n"
    for helper, want in ((sdk, "pure"), (local, "mem")):
        imported(helper, "_r(x *helper.Vec<byte>): _=x[0]", want)
        source = 'import "./facade.qq" as q\nimport "./helper.qq" as q\n_r(x *q.Vec<byte>): _=x[0]\n'
        rc, data = run(new, source, "mem", True, "mem", helper, local if helper == sdk else sdk)
        require(rc == 0 and data["pkgs"][0]["uses"] == want, (source, helper, rc, data))

    # A type or constant with the same spelling does not hide a function.
    for ty, want in (("*byte", "alloc mem"), ("[]byte", "alloc")):
        use = f"_r(x {ty}) uses alloc:\n a=filled(1,x)\n _=a[0][0]\n"
        for source, helper, facade in (
            ("import std/vec.*\nimport helper.*\n" + use, "const filled=7\n", ""),
            ("import std/vec.*\nimport facade: filled\n" + use, "struct filled: item byte\n",
             'pub import "./helper.qq": filled\n'),
            ("import helper: filled\n" + use, "pub import std/vec: filled\n", ""),
            ("import std/vec\n_peek<T>(x T): _=x[0][0]\n_go<T>(x T):\n a=vec.from(x)\n _peek(&a)\n"
             f"_r(p []{ty}) uses alloc: _go(p)\n", "", ""),
        ):
            rc, data = run(new, source, "alloc,mem", True, "mem", helper, facade)
            require(rc == 0 and data["pkgs"][0]["uses"] == want, (source, helper, rc, data))

    # Repeated explicit arguments get fresh syntax IDs. Count concrete
    # specializations once, including when two caller types alternate.
    row = "packed struct Row<T>: tag byte, value T\nstruct Key: n byte\n"
    step = "_step<A,B>(x Row<A>,key B): _=&x.value\n"
    relay = row + step + "_relay<U>(x Row<U>):\n k=Key{0}\n" + " _step<U,Key>(x,k)\n" * 128
    calls = "".join(f"_r{i}(x Row<{('byte', 'bool')[i%2]}>): _relay(x)\n" for i in range(128))
    pure(None, new, relay + calls)
    denied(None, new, relay + calls + "_wide(x Row<uint>): _relay(x)\n", "mem")

    # Implicit receivers share the declaration's type slots. The alignment
    # of a field matters only at a call to the method taking its address.
    methods = "packed struct Box<T>: tag byte, value T\nBox._borrow(): _=&value\nBox._ignore(): _=tag\n"
    for ty, other in (("byte", "uint"), ("uint", "byte")):
        body = methods + f"_r(b Box<{ty}>,w Box<{other}>):\n b._borrow()\n w._ignore()\n"
        if ty == "byte":
            pure(None, new, body)
        else:
            denied(None, new, body, "mem")

    # The same argument sequence can bind different type parameters.
    peek = "packed struct Pair<T>: k byte,v T\n_peek<A,B>(x Pair<A>,y Pair<B>): _=&x.v\n"
    relay = "_relay<T,U>(a T,b U):\n _peek(x=a,y=b)\n _peek(y=a,x=b)\n"
    denied(None, new, peek + relay + "_r(a Pair<byte>,b Pair<uint>): _relay(a,b)\n", "mem")

    # Eight levels of pairs expand to 511 nodes before the last field.
    pairs = "Pair<" * 8 + "byte" + ">" * 8
    tail = ("struct Pair<T>: a T, b T\npacked struct Cell<T>: tag byte, v T\n"
            "_peek<T>(x Cell<T>): _=&x.v\n"
            f"struct Tail: a {pairs}, z uint\n_r(x Cell<Tail>): _peek(x)\n")
    denied(None, new, tail, "mem")
    pure(None, new, tail.replace("z uint", "z byte"))

    # Parameter names can shadow scalar types. Only the actual field
    # determines alignment, in both directions.
    packed_row = "packed struct Row<X>: k byte, v X\n"
    denied(None, new, packed_row + "_take<byte>(x Row<byte>): _=&x.v\n_r(x Row<uint>): _take(x)\n", "mem")
    pure(None, new, packed_row + "_take<uint>(x Row<uint>): _=&x.v\n_r(x Row<byte>): _take(x)\n")

    # Equal spellings in distinct scopes can select different field types.
    relay = "struct U: x byte\n" + packed_row + "_plain() Row<U>: Row<U>{0,U{0}}\n"
    relay += "_take<T>(r Row<T>): _=&r.v\n_relay<U>(r Row<U>):\n _take(_plain())\n _take(r)\n"
    denied(None, new, relay + "_r(r Row<uint>): _relay(r)\n", "mem")
    pure(None, new, relay + "_r(r Row<byte>): _relay(r)\n")

    # An inferred return belongs to the function that supplied the type.
    take = "_take<T>(r Row<T>): _=&r.v\n"
    for element, arg, want in (("uint", "byte", "mem"), ("byte", "uint", "pure")):
        source = packed_row + take + f"_plain() Row<{element}>: Row<{element}>{{}}\n"
        source += f"_get<{element}>(x {element}): _plain()\n_r(x {arg}): _take(_get(x))\n"
        memory(source, want)

    # A call on self can rename the receiver slots and bind its own.
    getter = packed_row + take + "struct Box<A,B>: item Row<B>, spare A\n"
    for result in ("", " Row<A>"):
        body = getter + f"Box<B,A>._get<C>(x Row<A>,tag C){result}: x\n"
        body += "Box<R,S>._use<D>(tag D): _take(_get(item,tag))\n"
        denied(None, new, body + "_r(b Box<byte,uint>): b._use(true)\n", "mem")
        pure(None, new, body + "_r(b Box<uint,byte>): b._use(true)\n")

    # A copy can project a field defined in another file.
    for kind, other, want in (("*byte", "[]byte", "mem"), ("[]byte", "*byte", "pure")):
        helper = f"struct A: data {kind}\n"
        for expr in ("a.data", "[a.data][0]", "(1,a.data).1"):
            imported(helper, f"_r(a helper.A):\n x={expr}\n _=x[0]", want)
        imported("struct A<T,U>: data (T,U)\n", f"_r(a helper.A<{kind},{other}>): _=a.data.0[0]", want)

        # A tuple selector and a record field can share a spelling.
        pair = f"({kind},{other})"
        for src in (
            f"struct Row: _00 {kind}, _0 {other}\n_r(v Row): _=v._00[0]",
            f"_get<T,U>(a T,b U): (a,b)\n_r(a {kind},b {other}): _=_get(a,b).0[0]",
            f"_peek<T>(v T): _=v.0[0]\n_r(v {pair}): _peek(v)",
            f"_view<T>(v T): _=v[..1]\n_r(v {kind}): _view(v)",
        ):
            memory(src + "\n", want)

    # A borrowed array and an SDK container have different indexing rules.
    for access in ("[0]", "[..1]"):
        read = f"_peek<T>(p *T): _=p{access}\n"
        denied(None, new, read, "mem")
        denied(None, new, read + read.replace("_peek", "_other") + "_r(x *Vec<byte>): _other(x)\n", "mem")
        pure(None, new, read.replace("*T", "[]T"))
        denied(None, new, read + "_relay<U>(v U): _peek(&[v])\n_r(x byte): _relay(x)\n", "mem")
        pure(None, new, read + "_relay<U>(v *U): _peek(&*v)\n_r(x *Vec<byte>): _relay(x)\n")

    # Opened fields and variant payloads retain the caller's type arguments.
    for ty, want in (("*byte", "mem"), ("uint", "pure")):
        imported(cell, f"_read(use b *helper.Cell<{ty}>):\n p=item\n p+=1", want)
        event = cell + "enum Event<T>: take(Cell<T>),skip(T)\n"
        body = "\n  .take(b):\n   with b\n   _=item+1\n  .skip(x): _=x"
        imported(event, f"_read(x {ty}):\n match helper.Event.skip(x):" + body, want)
        event = f"enum Event: take(uint,{ty})\n"
        imported(event, "_read(e helper.Event):\n match e:\n  .take(i,x): _=x+i", want)

    packed = "packed struct Row: tag byte, value uint\n"
    for field, want in (("value", "mem"), ("tag", "pure")):
        imported(packed + "get() Row: Row{}\n", f"_read():\n with helper.get()\n _=&{field}", want)
    for helper, body, want in (
        (pointer, "_read(s []byte): _=helper.get(s)[0]", "mem"),
        (pointer, "_read(s []byte): _=helper.get(s)+1", "mem"),
        (pointer, "_read(s []byte):\n p=helper.get(s)\n p+=1", "mem"),
        (pointer, "_read(s []byte): _=*helper.get(s)+1", "pure"),
        ("struct Row: data *byte\n", "_read(p helper.Row): _=p.data+1", "mem"),
        (packed, "_read(p helper.Row): _=&p.value", "mem"),
        (packed, "_read(p helper.Row): _=&p.tag", "pure"),
        (packed.removeprefix("packed "), "_read(p helper.Row): _=&p.value", "pure"),
    ):
        imported(helper, body, want)

    for ty, width, member, want in (("*byte", "uint", "ptr", "mem"), ("uint", "byte", "len", "pure")):
        for helper, body in (
            (f"get(x {ty}): x", f"_probe(x {ty}): _=helper.get(x)+1"),
            (f"get(x {ty}) ?{ty}: x", f"_probe(x {ty}):\n if p=helper.get(x): _=p+1"),
            (f"get(x {ty}) ({ty},uint): (x,1)", f"_probe(x {ty}):\n p,i=helper.get(x)\n _=p+i"),
            (f"get(x []{ty}) []{ty}: x", f"_probe(x []{ty}): _=helper.get(x)[0]+1"),
            (f"get(x Fn() {ty}) Fn() {ty}: x", f"_probe(x Fn() {ty}):\n f=helper.get(x)\n _=f()+1"),
            ("get<T>(x T) T: x", f"_probe(x {ty}): _=helper.get(x)+1"),
            ("struct Box<A>: value A\nmake<T>(x T) Box<T>: Box<T>{x}\nget<T>(x Box<T>) T: x.value",
             f"_probe(x {ty}): _=helper.get(helper.make(x))+1"),
            ("get<T>(x []T) []T: x", f"item<T>(a []T) T: a[0]\n_probe(x []{ty}): _=item(helper.get(x))+1"),
            ("struct Leaf<A>: value ?A\nstruct Tree<B>: inner Leaf<B>\nTree<U>.get<B>(v B): inner.value",
             f"_probe(x helper.Tree<{ty}>):\n if p=x.get(true): _=p+1"),
            ('const LABEL="sample"', f"_probe(): _=helper.LABEL.{member}"),
            ("packed struct Row<T>: tag byte, value T", f"_probe(x helper.Row<{width}>): _=&x.value"),
        ):
            imported(helper + "\n", body, want)

    # The helper's alias belongs to its own module. Packing follows inline
    # members and stops when an access crosses a pointer.
    item = "struct Item<T>: v T\n"
    bag = "import facade as f\nstruct Bag<T>: i f.Item<T>\n"
    for ty, want in (("uint", "mem"), ("byte", "pure")):
        row = f"packed struct Row: k byte, v helper.Bag<{ty}>\n"
        imported(bag, row + "_r(r Row): _=&r.v", want, item)
        imported(bag, row + "_r(r Row): _=&r.v.i.v", want, item)
        helper = item + "packed struct Row<T>: k byte, v T\n"
        imported(helper, f"_r(x helper.Row<helper.Item<{ty}>>): _=&x.v", want)
        imported(helper, f"_r(x helper.Row<*helper.Item<{ty}>>): _=&x.v.v", "pure")

        # The imported generic can use a local type with another imported field.
        helper = f"struct Item: n {ty}\nstruct Box<T>: value T\n"
        member = "struct Local: wrapped helper.Item\npacked struct Row: k byte, v helper.Box<Local>\n"
        imported(helper, member + "_r(r Row): _=&r.v", want)

        # An imported method can return a pointer to a caller-owned record.
        node = "struct Node<T>: r *T, next *Node<T>\n"
        target = f"packed struct Row: k byte, v {ty}\n"
        deref = "import facade\n_r(n helper.Node<facade.Row>): _=&n.next.r.v"
        imported(node, deref, want, target)
        result = "packed struct Row<T>: k byte, v T\n"
        implicit = "struct Box<T>: item T\nBox.get() Row<T>: Row<T>{0 item}\n"
        imported(result + implicit, f"_r(b helper.Box<{ty}>):\n z=b.get()\n _=&z.v", want)
        wrap = "wrap<T>(x T) Row<T>: Row<T>{0 x}\n"
        relay = "import facade\n_r(x facade.Item):\n b=helper.wrap(x)\n _=&b.v"
        imported(result + wrap, relay, want, f"struct Item: x {ty}\n")

        # A non-generic name in scope does not hide a generic declaration.
        other = "byte" if ty == "uint" else "uint"
        mixed = f"import facade.*\nstruct Item: n {other}\nstruct Both: value Item<{ty}>\n"
        imported(mixed, "packed struct Row: k byte, v helper.Both\n_r(r Row): _=&r.v", want, item)

    # Distinct substitutions of one declaration can recur at every level.
    chain = "struct L0<T>: x T\n" + "".join(
        f"struct L{i}<T>: t T, a L{i-1}<byte>, b L{i-1}<bool>\n" for i in range(1, 11)
    )
    imported(chain, "packed struct Row: k byte, v helper.L10<byte>\n_r(r Row): _=&r.v", "pure")

    # A sibling can be qualified without an import. The SDK prelude can
    # supply the field type even in a file with an unrelated wildcard.
    row = "packed struct Row<T>: k byte, v T\n"
    probe = "_f<T>(r helper.Row<T>): _=&r.v\n_r(r helper.Row<uint>): _f(r)\n"
    rc, data = run(new, probe, "mem", True, "mem", row)
    require(rc == 0 and data["pkgs"][0]["uses"] == "mem", (probe, rc, data))
    sdk = "import facade.*\nstruct Item: tag Tag, data Vec<byte>\n"
    imported(sdk, "packed struct Row: k byte, v helper.Item\n_r(r Row): _=&r.v", "mem", "struct Tag: n byte\n")

    # A literal's alignment depends on its inferred element or tuple fields.
    take = row + "_take<T>(x T):\n r=Row<T>{v=x}\n _=&r.v\n"
    relay = take + "_relay<T,U>(b T,n U): _take([b,n])\n"
    denied(None, new, relay + "_r(b byte,n uint): _relay(b,n)\n", "mem")
    # The type of a fitting literal comes from the other element. A larger
    # literal can change the alignment of the entire array.
    for n in (255, 256):
        step = take + f"_pass<T>(a T): _take([a,{n}])\n_r(a byte): _pass(a)\n"
        if n == 255:
            pure(None, new, step)
        else:
            denied(None, new, step, "mem")
    # A fitting constant adopts the other element's type. Crossing the
    # byte boundary changes the alignment of the array in the packed row.
    for expr, want in (("256-1", "pure"), ("255+1", "mem")):
        step = take + "_pass<T>(a T): _take([a,helper.LIMIT])\n_r(a byte): _pass(a)\n"
        imported(f"LIMIT={expr}\n", step, want)
        imported("import facade as f\nLIMIT=f.X\n", step, want, f"X={expr}\n")
    # A leading shift sets the element type before the generic argument.
    shifted = take + "_pass<T>(a T): _take([1<<8,a])\n_r(a byte): _pass(a)\n"
    denied(None, new, shifted, "mem")
    pure(None, new, shifted.replace("[1<<8,a]", "[a,1<<8]"))
    nested = take + "_relay<T,U>(b T,n U): _take((b,[n+1]))\n"
    denied(None, new, nested + "_r(b byte,n uint): _relay(b,n)\n", "mem")
    pure(None, new, nested + "_r(b byte): _relay(b,b)\n")
    pure(None, new, take + "_r(b byte): _take([1,b])\n")

    # All grouped fields share a single array type.
    fields = ",".join(f"m_{i}" for i in range(64))
    group = f"struct Item: {fields} " + "[1]" * 8 + "byte\n"
    pure(None, new, group + "packed struct Row: k byte, v Item\n_r(r Row): _=&r.v\n")

    # This SDK record gets its alignment from a second SDK module.
    writer = "import std/bytes as f\npacked struct Row: k byte, v f.Writer\n_r(p *Row): _=&p.v\n"
    denied(None, new, writer, "mem")

    # A deep chain can end in a wide field. Repeated siblings may share it.
    chain = "".join(f"struct N{i}: x N{i-1}\n" for i in range(1, 66))
    chain += "".join(f"struct N{i}: a,b N{i-1}\n" for i in range(66, 76))
    tail = "packed struct Row: k byte, v N75\n_r(r Row): _=&r.v\n"
    denied(None, new, "struct N0: x uint\n" + chain + tail, "mem")
    pure(None, new, "struct N0: x byte\n" + chain + tail)

    view = "get(x const []byte) const []byte: x\n"
    for dest, want in (("const []byte", "pure"), ("[]byte", "mem")):
        imported(view, f"_probe(x const []byte): _=helper.get(x) as {dest}", want)

    # A bare call may obtain a pointer from a wildcard even in a file with no pointer type.
    for helper, want in ((pointer, "mem"), ("get(s []byte) uint: s.len\n", "pure")):
        source = "import helper.*\n_read(s []byte): _=get(s)+1\n"
        rc, data = run(new, source, "pure", True, "mem", helper)
        if want == "mem":
            require(rc == 1 and data["err"] == "fixture effect_denied:mem", (helper, rc, data))
        else:
            require(rc == 0 and data["pkgs"][0]["uses"] == want, (helper, rc, data))

    # An optional global is a value even when its name never occurs as a callee.
    for ty, want in (("*byte", "mem state"), ("uint", "state")):
        for imp, expr in (("helper", "helper.base"), ("helper.*", "base")):
            source = f"import {imp}\n_read():\n b={expr}\n if p=b: _=p+1\n"
            rc, data = run(new, source, "state,mem", True, "mem", f"mut base ?{ty}\n")
            require(rc == 0 and data["pkgs"][0]["uses"] == want, (source, ty, rc, data))

    # Look up names in the requested namespace before falling through to a wildcard.
    for prefix, facade in (
        ("import helper.*\nstruct Base: n uint", ""),
        ("import facade: Base\nimport helper.*", "struct Base: n uint\n"),
    ):
        source = prefix + "\n_read():\n b=Base\n if p=b: _=p+1\n"
        rc, data = run(new, source, "state,mem", True, "mem", "mut Base ?*byte\n", facade)
        require(rc == 0 and data["pkgs"][0]["uses"] == "mem state", (source, rc, data))

    # A callable import can have the same spelling as a built-in conversion.
    for imp, helper, body, want in (
        ("helper.*", "uint(x uint) ?*byte: none", "_read():\n if p=uint(1): _=p+1", "mem"),
        ("helper: uint", "uint(s []byte) uint: s.len", "_read(s []byte): _=uint(s)+1", "pure"),
    ):
        source = f"import {imp}\n{body}\n"
        rc, data = run(new, source, "mem", True, "mem", helper + "\n")
        require(rc == 0 and data["pkgs"][0]["uses"] == want, (source, rc, data))
