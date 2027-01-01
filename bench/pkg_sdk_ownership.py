"""Track cleanup through SDK calls, recursive fields and package functions."""

_CLIENT = "import std/http_tls\n"
_LOCK = _CLIENT + "import std/par\n_f(m *par.Locked<?http_tls.Client>): "
_SLOT = _CLIENT + "_f():\n u=mem.uninit<?http_tls.Client>()\n u.write(none)\n "
_CYCLE = """struct Ticket: id uint
Ticket.close() uses io: _=id
struct Head<T>: item Ticket, tail Vec<Tail<T>>
struct Tail<T>: head Vec<Head<T>>
struct Left<A,B>: item A, ref *B, right Vec<Right<B,A>>
struct Right<A,B>: left Vec<Left<B,A>>
struct Chain<A,B,C>: item A, next Vec<Chain<B,C,A>>
struct Empty<T>: next Vec<Empty<T>>
"""


def check(qq, root, std, fixture):
    def run(tag, source, effects, relay=None, *, sdk=std, check_source=True):
        peers = {"relay": relay} if relay else None
        fixture(qq, root / tag, sdk, source, effects, peers, check_source=check_source)

    # The replacement has no payload. Only the displaced value may need cleanup.
    opt = _CLIENT + "import std/opt\n"
    run("take", opt + "_f(p *?http_tls.Client): _=opt.take(p)", "io")
    run("replace", opt + "_f(p *? ?http_tls.Client): _=opt.replace(val=none,slot=p)", "io")
    run("moved", opt + "_f(p *?http_tls.Client) ?http_tls.Client: opt.take(slot=p)", "pure")

    # Looking up Head first must leave the same result for Tail as a direct lookup.
    sdk = root / "sdk"
    sdk.mkdir(parents=True)
    (sdk / "vec.qq").write_text("struct Vec<T>: ptr *T,len uint,cap uint\n", encoding="utf-8")
    (sdk / "cycle.qq").write_text(_CYCLE, encoding="utf-8")
    for tag, params, effects in (
        ("direct", "t cycle.Tail<uint>", "io"),
        ("indirect", "h *cycle.Head<uint>,t cycle.Tail<uint>", "io"),
        ("selected", "h *cycle.Left<uint,uint>,t cycle.Right<uint,cycle.Ticket>", "io"),
        ("borrowed", "h *cycle.Left<uint,uint>,t cycle.Right<cycle.Ticket,uint>", "pure"),
        ("rotate", "t cycle.Chain<uint,uint,cycle.Ticket>", "io"),
        ("empty", "t cycle.Empty<cycle.Ticket>", "pure"),
    ):
        run(tag, f"import std/cycle\n_f({params}): _=&t", effects, sdk=sdk)

    vec = _CLIENT + "_f(v *Vec<http_tls.Client>): "
    pop = _CLIENT + "take(v *Vec<http_tls.Client>): v.pop()"
    run("pop", vec + "_=relay.take(v)", "io", pop)
    run("return_pop", vec + "relay.take(v)", "pure", pop)
    run("generic_pop", vec + "_=relay.take(v)", "io", "take<T>(v *Vec<T>): v.pop()")
    run("explicit_pop", vec + "_=relay.take<http_tls.Client>(v)", "io", "take<T>(v *Vec<T>) ?T: v.pop()")
    run("typed_pop", vec + "_=relay.take(v)", "io", "take<T>(v *Vec<T>) ?T: v.pop()")
    pair = ("struct Pair<T,U>: first Vec<T>, second Vec<U>\n"
            "items<T,U>(b *Pair<U,T>,n uint) *Vec<T>: &b.second")
    for tag, args, effects in (("right", "uint,http_tls.Client", "io"), ("left", "http_tls.Client,uint", "pure")):
        run(tag, _CLIENT + f"_f(w *relay.Pair<{args}>): relay.items(n=0,b=w).clear()", effects, pair)
    guard = "import std/par\nguard<T>(m *par.Locked<T>) par.LockGuard<T> uses sync: m.lock()"
    run("guard_call", _LOCK + "\n g=relay.guard(m)\n g.set(none)", "io sync", guard)
    run("guard_return", _LOCK + "_=relay.guard(m)", "sync", guard)
    inferred = "import std/par\nguard<T>(n uint,m *par.Locked<T>) uses sync: m.lock()"
    use = "\n g=relay.guard(m=m,n=0)\n "
    run("guard_inferred", _LOCK + use + "g.set(none)", "io sync", inferred)
    run("guard_view", _LOCK + use + "_=g.as_mut()", "sync", inferred)
    holder = ("import std/par\nstruct Cell<T>: l par.Locked<T>\n"
              "items<T>(w *Cell<T>) *par.Locked<T>: &w.l")
    cell = _CLIENT + "_f(w *relay.Cell<?http_tls.Client>):\n g=relay.items(w).lock()\n "
    run("items_set", cell + "g.set(none)", "io sync", holder)
    run("items_view", cell + "_=g.as_mut()", "sync", holder)
    pick = _CLIENT + "_pick<T>(ok bool, item T) T: item\nmake() uses alloc: _pick(item=http_tls.client(),ok=true)"
    run("pick", "_f(): _=relay.make()", "alloc io", pick)
    replace = "\n g=m.lock()\n g.set(none)"
    run("guard", _LOCK + replace, "io sync")
    # Resolving a numeric result revisits the guard's imported type.
    probe = "\n_probe(a *par.Locked<uint>): _=a.get()+1"
    run("guard_revisit", _LOCK + replace + probe, "io sync")
    scalar = _CLIENT + "import std/par\n_f(m *par.Locked<?uint>,c *par.Locked<?http_tls.Client>):\n _=c"
    run("guard_scalar", scalar + replace + probe, "sync")
    wake = "import std/net\nimport std/par\n_f(m *par.Locked<net.PollWaker>):"
    wake += "\n g=m.lock()\n p=g.as_mut()\n _=p.wake()"
    run("guard_borrow", wake + probe, "io sync")
    run("guard_formal", wake, "io sync")
    nested = _LOCK.replace("<?http_tls.Client>", "<par.Locked<?http_tls.Client>>")
    run("guard_nested", nested + "\n g=m.lock()\n p=g.as_mut()\n p.set(none)" + probe, "io sync")
    # The returned parameter can be in any slot. Its method belongs to the caller's type.
    pair = """struct Local: n uint
Local.read() uint: n
struct Remote: n uint
Remote.read() uint uses io: n
struct Pair<A,B>: first A,second B
Pair<A,B>.pick() B: second
make<A,B>(a A,b B) Pair<A,B>: Pair<A,B>{a b}
"""
    (sdk / "choices.qq").write_text(pair, encoding="utf-8")
    for first, second, mask in (("Local", "Remote", "io"), ("Remote", "Local", "pure")):
        src = f"import std/choices\n_f(p *choices.Pair<choices.{first},choices.{second}>):"
        body = "\n v=p.pick()\n _=v.read()"
        run("pick_" + second, src + body, mask, sdk=sdk)
        types = f"choices.{first},choices.{second}"
        src = f"import std/choices\n_f(a choices.{first},b choices.{second}):\n p=choices.make<{types}>(a,b)"
        run("make_" + second, src + body, mask, sdk=sdk)
    run("guard_read", _LOCK + "\n g=m.lock()\n _=g.as_mut()", "sync")
    run("slot", _SLOT + "u.drop_in_place()", "io mem")
    run("return_slot", _SLOT + "u.take()", "mem")
    run("vec", _CLIENT + "_f():\n v=vec.new<http_tls.Client>()\n v.clear()\n v", "io")

    # The package scan runs before checking temporary receivers and type arguments.
    run("chain", _LOCK + "m.lock().set(none)", "io sync", check_source=False)
    entry = _CLIENT + "struct Entry<T>: item T\n"
    make = "make(): Entry{item=http_tls.client()}"
    run("entry", "_f(): _=relay.make()", "io", entry + make, check_source=False)
    run("closed", "_f(): _=relay.make()", "pure", entry + "Entry<T>.close() {}\n" + make, check_source=False)

    # Invoking an interface uses its declared method. Passing a view alone is pure.
    run("work", "import std/par\n_f(w par.Work): w.exec()", "mem sync")
    run("range_work", "import std/par as jobs\n_f(w jobs.RangeWork):\n other=w\n other.run(0,1)", "mem sync")
    run("sink", "_f(w relay.Sink): _=w.write(str.buf_new())", "io sync", "pub import std/log: Sink")
    run("pass_work", "import std/par\n_f(w par.Work): _=&w", "pure")
    run("local_work", "iface Work: exec()\n_f(w Work): w.exec()", "pure")

    # Identical method names can select different effects and returned owners.
    (sdk / "switches.qq").write_text(
        "iface Local: get() uint\niface Remote: get() uint uses io\n"
        "struct Ticket: n uint\nTicket.close() uses sync: _=n\n"
        "iface Source: get() Ticket\niface Handle: close() uses io\n", encoding="utf-8")
    for owner, effect in (("Local", "pure"), ("Remote", "io"), ("Source", "sync")):
        run("get_" + owner, f"import std/switches\n_f(x switches.{owner}): _=x.get()", effect, sdk=sdk)
    handle = "import std/switches\n_f(x switches.Handle): "
    run("handle", handle + "_=&x", "pure", sdk=sdk)
    run("close_handle", handle + "x.close()", "io", sdk=sdk)
