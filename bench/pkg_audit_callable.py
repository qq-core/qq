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
