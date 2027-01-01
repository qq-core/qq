"""Check capability reporting for declared callable types, payloads and shadowed names."""


def check(old, new, denied, pure, run, require):
    http = "import std/http\n"
    for decl in (
        "struct Reader: read fn(*http.Conn)",
        "struct Reader: read Fn() ?http.Conn",
        "_read(c const *http.Conn): _=c",
        "_read() ?http.Conn: none",
        "iface Reader: read(c const *http.Conn)",
        "iface Reader: read() ?http.Conn",
        "_read() uint!bad(*http.Conn): 4",
        "struct Reader: read Fn() uint!bad(*http.Conn)",
        "type ReadError=bad(*http.Conn)",
    ):
        denied(old, new, http + decl + "\n", "io net")
    # Array bounds can name a host type even when the element is a byte.
    for decl in (
        "struct Row: data byte[sizeof(http.Conn)]",
        "struct Row: data byte[(http.Conn.name as str).len]",
        # The package walk also visits generic declarations before instantiation.
        "_width<T>(a byte[(1 as http.Conn) as uint]) uint: a.len",
        "struct Sink: push Fn([1+alignof(*http.Conn)]byte)",
        "_read():\n data byte[http.Conn.size]\n _=data.len",
    ):
        denied(old, new, http + decl + "\n", "io net")
    denied(old, new, "import std/http: Conn\nstruct Row: data byte[Conn.align]\n", "io net")
    # A runtime parameter cannot hide a module in a constant length.
    denied(old, new, "import std/http as h\n_read(h uint) uint:\n data byte[sizeof(h.Conn)]\n data.len+h\n", "io net")
    wild = "import std/http.*\n"
    denied(old, new, wild + "struct Row: data byte[sizeof(Conn)]\n", "io net")
    # An unapplied generic declaration does not shadow a concrete import.
    denied(old, new, wild + "struct Conn<T>: v T\nstruct Row: data byte[Conn.name.len]\n", "io net")
    pure(None, new, wild + "struct Conn<T>: v T\n_read(x *Conn<byte>) uint: 1\n")
    # A listed value or generic type leaves the concrete wildcard type visible.
    for helper in ("Conn() uint: 0", "struct Conn<T>: v T", "struct Conn: v byte"):
        source = wild + "import helper: Conn\nstruct Row: data byte[sizeof(Conn)]\n"
        rc, report = run(new, source, allow="io,net", helper=helper + "\n", check_first=True)
        expected = "pure" if helper == "struct Conn: v byte" else "io net"
        require(rc == 0 and report["pkgs"][0]["uses"] == expected, (helper, rc, report))
    source = wild + "import helper.*\nstruct Row: p *Conn<byte>\n"
    rc, report = run(new, source, helper="struct Conn<T>: v T\n", check_first=True)
    require(rc == 0 and report["pkgs"][0]["uses"] == "pure", (source, rc, report))
    # Follow the defining SDK type through public imports before matching its kind.
    source = "import helper: UdpSocket\nimport std/bytes.*\n_drop(s UdpSocket): _=s\n"
    rc, report = run(new, source, allow="io", helper="pub import std/net: UdpSocket\n", check_first=True)
    require(rc == 0 and report["pkgs"][0]["uses"] == "io", (source, rc, report))
    # Here name is a constant. An unrelated function named read_all has no part in the length.
    source = "import std/fs.*\nimport helper as read_all\nstruct Row: data byte[read_all.name.len]\n"
    rc, report = run(new, source, helper='name="abc"\n', check_first=True)
    require(rc == 0 and report["pkgs"][0]["uses"] == "pure", (source, rc, report))
    pure(None, new, wild + "struct Row<Conn>: data byte[Conn.name.len]\n")
    pure(None, new, wild + "struct Row<Conn>: data byte[Conn.size][sizeof(Conn)+1]\n")
    pure(None, new, wild + "struct Conn: n uint\nstruct Row: data byte[alignof(*Conn)]\n")
    pure(None, new, "import std/bytes\nstruct Row: data byte[sizeof(*bytes.Writer)]\n")
    denied(old, new, "struct Callback: f OwnedFn(uint) uses sync\n", "sync")
    denied(old, new, "struct Callback: f Fn() uses trap alloc io\n", "alloc io panic")
    denied(old, new, http + "struct Reader: read fn(Fn() ?http.Conn uses mem) bool\n", "io mem net")
    denied(None, new, "iface Runner: run(cb Fn() uses io) uses sync\n", "io sync")
    denied(None, new, "mut G ?Fn() uses io = none\n", "io state")
    for name in ("unknown", "audit_depth"):
        rc, report = run(new, f"struct Callback: f Fn() uses mem {name}\n", effect="mem")
        require(rc == 1 and report["err"] == "unknown_eff:" + name, (rc, report))

    widen = "_read(cb Fn() uint uses sync): _=cb as ?Fn() uint uses sync "
    denied(None, new, widen + "io\n", "sync")
    rc, report = run(new, widen + "unknown\n", effect="mem")
    require(rc == 1 and report["err"] == "unknown_eff:unknown", (rc, report))

    # Type parameters, local types and named imports take precedence over wildcards.
    fs = "import std/fs.*\n"
    for source in (
        "struct File: n uint\n_id(x File) File: x",
        "struct Row<T>: n T\nRow.get() T: n",
        "_id<T>(f Fn(?T) uint) uint: f(none)",
        "import std/http: Req\nstruct Handler: f fn(Req)",
        "_len(p *Vec<Buf>) uint: p.len",
    ):
        pure(None, new, fs + source + "\n")
    denied(old, new, fs + "_read(f *File): _=f\n", "io")
    denied(None, new, fs + "struct Holder<File>: f ?File\n_read(f *File): _=f\n", "io")
    pure(old, new, http + "struct Handler: f fn(*http.Req) uint\n")

    # Local functions take precedence over builtins and wildcard imports.
    pure(None, new, 'cpu_count() uint: 7\ntest "local": assert(cpu_count()==7)\n')
    local_time = "import std/time.*\nunix_ms() uint: 7\n"
    pure(None, new, local_time + 'test "local": assert(unix_ms()==7)\n')
    denied(None, new, local_time + 'test "host": _=time.unix_ms()?\n', "io")

    # Keep lambda input types across files, including a renamed receiver parameter.
    for ty, expected in (("*byte", "mem"), ("[]byte", "pure")):
        helper = (f"apply(x {ty},f fn({ty}) byte) byte: f(x)\n"
                  "struct Box<T>: item T\nBox<U>.map_to<R>(f fn(U) R) R: f(item)\n"
                  f"iface Action: apply(f fn({ty}) byte) byte\n")
        for owner, expr in (
            (ty, "helper.apply(p,|v| v[0])"),
            (ty, "helper.apply(f=|v| v[0],x=p)"),
            (f"helper.Box<{ty}>", "p.map_to<byte>(f=|v| v[0])"),
            ("helper.Action", "p.apply(|v| v[0])"),
        ):
            source = f"import helper\n_probe(p {owner}) byte: {expr}\n"
            rc, report = run(new, source, allow="mem", effect="mem", helper=helper, check_first=True)
            require(rc == 0 and report["pkgs"][0]["uses"] == expected, (source, rc, report))
        other = "[]byte" if ty == "*byte" else "*byte"
        source = (f"apply(x {other},f fn({other}) byte) byte: f(x)\n"
                  f"_probe(p {ty},apply fn({ty},fn({ty}) byte) byte) byte: apply(p,|v| v[0])\n")
        rc, report = run(new, source, allow="mem", effect="mem", check_first=True)
        require(rc == 0 and report["pkgs"][0]["uses"] == expected, (source, rc, report))

        # The only evidence for T is the specialized function held by the alias.
        helper = "pick<T>(x ?T,f fn(T) byte) byte:\n if p=x: return f(p)\n 0\n"
        source = f"import helper\n_probe() byte:\n a=helper.pick<{ty}>\n b=a\n b(none,|v| v[0])\n"
        rc, report = run(new, source, allow="mem", effect="mem", helper=helper, check_first=True)
        require(rc == 0 and report["pkgs"][0]["uses"] == expected, (source, rc, report))
