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
    def imported(helper, body, want):
        rc, data = run(new, f"import helper\n{body}\n", "mem", True, "mem", helper)
        require(rc == 0 and data["pkgs"][0]["uses"] == want, (body, helper, rc, data))

    pointer = "get(s []byte) *byte: &s[0]\n"
    packed = "packed struct Row: tag byte, value uint\n"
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
