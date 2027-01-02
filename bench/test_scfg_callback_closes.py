#!/usr/bin/env python3
"""Check helper close paths, branch joins and cleanup reads in both Safety CFG solvers."""
import argparse
from pathlib import Path
import tempfile

from cases import Case, build_cases
from safety_cfg_cutover import GateError
from test_scfg_invocation_loans import inspect, variant
from scfg_test_args import matching_results, parse_compilers
from test_scfg_named_local_view import GENERIC, REPAIR


def issue(line, message, mutation=None, binding=None):
    return ("E130" if binding else "E123", (line, 2), (binding, 2) if binding else None,
            (mutation or line, 2), message)


def conditional(line, name):
    return issue(line, f"helper may leave '{name}' only conditionally closed")


def closed(line, name):
    return issue(line, f"use of closed/freed variable '{name}'", line - 1)


def relay(line):
    return [closed(line, "s")]


def twice(line):
    return [conditional(line, "v"),
            issue(line + 1, "double-close of already-closed 'v'", line)]


def wide_closes():
    # Slot 63 is the first overflow argument. Check it against both neighbors.
    for padding, name, body, conditional_owner in (
        (61, "boundary", "x.close()\n if b: y.close()", "y"),
        (62, "both_arms", "if b: x.close()\n else: x.close()", None),
        (62, "one_arm", "if b: x.close()", "x"),
        (62, "early_exit", "if b: return\n x.close()", "x"),
        (62, "closed_exit", "x.close()\n if b: return\n y.close()", "y"),
        (255, "partial", "if b { x.close(); y.close() }\n else: x.close()", "y"),
        (255, "swapped", "x.close()", None),
    ):
        names = ",".join(f"p{i}" for i in range(padding))
        params = names + " uint,x,y *D,b bool"
        zeros = "0," * padding
        program = "struct D: n uint\nD.close(): _=0\n"
        call = "end"
        if name == "swapped":
            call = "relay"
            program += f"relay({params}): end({zeros}y,x,b)\n"
        program += f"end({params}):\n {body}\n"
        program += f"f(b bool) uint:\n x=D{{}}\n y=D{{}}\n {call}({zeros}&x,&y,b)\n"
        line = program.count("\n")
        expected = [conditional(line, conditional_owner)] if conditional_owner else []
        if name == "swapped":
            program += " y.n\n"
            expected.append(closed(line + 1, "y"))
        else:
            program += " 0\n"
        yield Case("wide_" + name, "ownership", "check", "err:E123" if expected else "pass", program), expected


def owned_callbacks(fixtures):
    close = fixtures["owned_fn_callback_close_capture"]
    retain = fixtures["owned_fn_callback_retain_capture"]

    def captured(line, col):
        return "E123", (line, col), None, None, "cannot close a captured owner inside an owned closure"

    def saved(line):
        return ("E122", (line, 4), (line, 4), (line, 4),
                "method may store a reference to the local receiver in a global (use a global receiver or copy the data)")

    yield close, [captured(7, 52)]
    yield variant(close, "owned_alias", [("k(1,&m)", "h=k; h(1,&m)")], "err:E123"), [captured(7, 57)]
    yield variant(close, "owned_ptr_alias", [("k(1,&m)", "p=&m; k(1,p)")], "err:E123"), [
        ("E123", (7, 58), None, None, "cannot manually close element borrowed from 'self'"),
    ]
    yield variant(close, "owned_mutable_input", [("p.close(); ", "")], "err:E123"), [captured(7, 52)]
    yield retain, [saved(9)]
    yield variant(retain, "owned_const_closure", [
        ("saved=p; ", ""), ("fn(const *Mark<uint>) uint", "Fn(const *Mark<uint>) uint uses state"),
    ]), []
    yield variant(retain, "owned_const_reader", [("saved=p; ", ""), ("k(&m)", "p=&m; k(p)")]), []
    yield variant(close, "owned_named", [
        ("|k Fn", "|b uint,k Fn"), ("f(end)", "f(k=end,b=2)"),
    ], "err:E123"), [captured(7, 59)]
    thin = variant(close, "owned_thin", [
        ("Fn(uint,*Mark<uint>) uint uses state", "fn(uint,*Mark<uint>) uint"),
    ], "err:E123")
    yield thin, [captured(7, 41)]
    yield variant(thin, "owned_thin_alias", [("k(1,&m)", "h=k; h(1,&m)")], "err:E123"), [captured(7, 46)]
    yield variant(thin, "owned_pointer", [("k(1,&m)", "p=&m; k(1,p)")], "err:E123"), [
        ("E123", (7, 47), None, None, "cannot manually close element borrowed from 'self'"),
    ]
    yield variant(thin, "owned_unrelated", [
        ("p.close(); ", ""), ("k(1,&m)", "x=Mark<uint>{m.x}; p=&x; k(1,p)"),
    ]), []
    yield variant(thin, "owned_ambiguous", [
        ("p.close(); ", ""), ("k(1,&m)", "x=Mark<uint>{1}; y=Mark<uint>{2}; p=if m.x==3: &x else: &y; k(1,p)"),
    ], "err:E123"), [("E123", (7, 101), None, None, "ambiguous cleanup target, close each owner in its own branch")]

    # A close never erases an independent escape through the same call.
    global_target = ("end(n", "mut saved ?*Mark<uint>=none\nend(n")
    yield variant(close, "owned_retained", [
        global_target, ("p.close(); n", "saved=p; p.close(); n"),
    ], "err:E122"), [saved(9), captured(8, 52)]
    yield variant(close, "owned_retained_sibling", [
        global_target, (" f=move", " other=Mark<uint>{4}\n f=move"), ("k(1,&m)", "saved=&other; k(1,&m)"),
    ], "err:E122"), [saved(10), captured(9, 66)]


def open_interfaces(view):
    def check(name, source, owner, element=False, *, module=False, flags=()):
        case = Case(name, "temporal", "check", "err:E123" if owner else "pass",
                    source + ("\n" if module else "\nmain(): _=0\n"), check_flags=flags)
        if not owner:
            return case, []
        line = len(source.splitlines())
        code, _, binding, mutation, message = closed(line, owner)
        site = (line, source.splitlines()[-1].index(owner) + 1)
        expected = [(code, site, binding, mutation, message)]
        if element:
            expected.append(("E130", site, site, mutation, view))
        return case, expected

    yield check("open_wrapped_input", """iface Reading: read() uint
struct Packet: input Reading
iface Desk: accept(x Packet)
review(d Desk,sensor Reading) uint:
 v=Packet{input=sensor}
 d.accept(v)
 sensor.read()""", "sensor", module=True)
    for mode, arg, ref in (("copy", "pair", ""), ("address", "&pair", "*")):
        record = f"""struct Meter: value uint
Meter.close(): value=0
struct Pair: first **Meter,second const *Meter,flag uint
iface Desk: accept(x {ref}Pair)
review(d Desk) uint:
 unit=Meter{{value=7}}
 other=Meter{{value=8}}
 link=&unit
 pair=Pair{{first=&link second=&other flag=4}}
 d.accept({arg})
"""
        yield check(f"open_{mode}_link", record + " unit.value", "unit", module=True)
        yield check(f"open_{mode}_readonly", record + " other.value+pair.flag", None, module=True)
    yield check("open_fresh_result", """struct Meter: value uint
iface Desk: sample() *Meter
review(d Desk) uint:
 m=d.sample()
 m.value""", None, module=True)

    receiver = """iface Sink:
 flush() uses alloc
forward(s Sink) uses alloc: s.flush()
visit(s Sink) uses alloc:
 forward(s)
 s.flush()"""
    yield check("open_receiver", receiver, "s")

    # A forwarded receiver can change a local record without consuming it.
    counter = """iface Sink: write()
struct Count: n uint
Count.write(): n++
forward(s Sink): s.write()
visit() uint:
 c=Count{n=0}
"""
    read = " forward(&c)\n c.n"
    yield check("open_counter", counter + read, None, module=True)
    yield check("open_saved_counter", counter + " s Sink=&c\n forward(s)\n c.n", None, module=True)
    closing = counter.replace("n++", "self.close()\nCount.close(): n=0")
    yield check("open_closing_counter", closing + read, "c", module=True)
    stale = counter + " p=&c.n\n forward(&c)\n *p\n"
    yield Case("open_counter_view", "temporal", "check", "err:E130", stale), [
        ("E130", (9, 3), (7, 4), (8, 2), GENERIC + REPAIR),
    ]

    owner = """struct Ticket:
 id int
Ticket.close() uses alloc: id=0
"""
    local = owner + """iface Ask:
 take(x *Ticket) uses alloc
struct Reader:
 n uint
Reader.take(x *Ticket) uses alloc: _=x.id
send(q Ask, x *Ticket) uses alloc:
 q.take(x)
 _=x.id"""
    yield check("known_reader", local, None)
    yield check("external_reader", local, "x", module=True)
    yield check("library_reader", local, "x", flags=("--library",))

    # A direct slice parameter retains a copy dependency across the wrapper.
    for key, prefix in (("write", ""), ("read", "const ")):
        item = prefix + "[]Ticket"
        for wrapper, decl, ty, value in (
            ("enum", f"enum Parcel: batch({item}), empty", "Parcel", "Parcel.batch(a)"),
            ("optional", "", f"?{item}", "a"),
        ):
            yield check(f"open_{wrapper}_{key}", owner + f"""{decl}
iface Inspector:
 take(x {ty}) uses alloc
visit(q Inspector, a {item}) uses alloc:
 box {ty}={value}
 q.take(box)
 _=a[0].id""", None if prefix else "a", element=True)

    # The first slot using the high bit must retain its other effects.
    params = ", ".join(f"v{i} uint" for i in range(62))
    values = ", ".join("0" for _ in range(62))
    yield check("open_first_high", owner + f"""iface Wide:
 take({params}, x *Ticket) uses alloc
visit(q Wide, x *Ticket) uses alloc:
 q.take({values}, x)
 _=x.id""", "x")

    for n in (0, 62):
        # The last two parameters share a mask bit in the wide signature.
        prefix = "".join(f"n{i} int," for i in range(n))
        args = "0," * n
        body = owner + f"""iface Sink:
 take({prefix}item *Ticket,view const *Ticket) uses alloc
forward(s Sink,a,b *Ticket) uses alloc: s.take({args}a,b)
visit(s Sink,a,b *Ticket) uses alloc:
 forward(s,a,b)
"""
        yield check(f"open_owner_{n}", body + " _=a.id", "a")
        yield check(f"open_view_{n}", body + " _=b.id", None)

    for key, field, code in (("empty", "", None), ("owner", " ticket *Ticket\n", "E123")):
        yield check(f"open_cycle_{key}", owner + f"""struct Node:
 next ?*Node
{field}iface Sink:
 take(value *Node) uses alloc
visit(s Sink,x *Node) uses alloc:
 s.take(x)
 _=x""", "x" if code else None)
    for key, kind, closed_input in (("write", "*Ticket", "x"), ("read", "const *Ticket", None)):
        yield check(f"open_moved_{key}", owner + f"""struct Packet:
 held Ticket
 target {kind}
iface Sink:
 take(v Packet) uses alloc
forward(s Sink,v Packet) uses alloc: s.take(v)
visit(s Sink,x *Ticket) uses alloc:
 p=Packet{{held=Ticket{{id=1}} target=x}}
 forward(s,p)
 _=x.id""", closed_input)

    for key, kind, closed_input in (("write", "[]*Ticket", "p"), ("read", "const []*Ticket", None)):
        yield check(f"open_nested_{key}", owner + f"""struct Packet:
 target {kind}
iface Sink:
 take(v *Packet) uses alloc
visit(s Sink,p *Packet) uses alloc:
 s.take(p)
 _=p""", closed_input)

        yield check(f"open_slice_{key}", owner + f"""iface Sink:
 take(v {kind}) uses alloc
visit(s Sink,xs {kind}) uses alloc:
 s.take(xs)
 _=xs[0].id""", "xs" if closed_input else None, element=True)
        yield check(f"open_slice_field_{key}", owner + f"""struct Packet:
 target {kind}
iface Sink:
 take(v Packet) uses alloc
forward(s Sink,v Packet) uses alloc: s.take(v)
visit(s Sink,xs {kind}) uses alloc:
 p=Packet{{target=xs}}
 forward(s,p)
 _=xs[0].id""", "xs" if closed_input else None, element=True)


def samples(selfhost_only=False):
    view = "use of view after owner was closed"
    if selfhost_only:
        yield from open_interfaces(view)
    yield from wide_closes()
    prefix = "ownership_callback_"
    all_cases = {c.name: c for c in build_cases()}
    yield from owned_callbacks(all_cases)
    fixtures = {k[len(prefix):]: c for k, c in all_cases.items() if k.startswith(prefix)}
    yield fixtures["branch"], [closed(11, "p")]
    owner = "use of closed/freed variable 'p'"
    yield fixtures["backedge"], [
        ("E123", (11, 5), None, (11, 3), owner), ("E123", (13, 2), None, (11, 3), owner),
    ]
    # Reading p reports the close once. The separate view on the same line still needs its own diagnostic.
    box = """struct Box: n uint
Box.close(): n=0
"""
    yield Case("external_anchor", "ownership", "check", "err:E123", box + """read(p *Box) uint:
 v=&p.n
 p.close()
 p.n+*v
""", allow_extra=("E130",)), [
        closed(6, "p"), ("E130", (6, 7), (4, 4), (5, 2), view),
    ]
    # A later argument can close an earlier input after its copy was checked.
    yield Case("external_later_close", "ownership", "check", "err:E130", box + """probe(p *Box,n uint) uint: p.n+n
finish(p *Box) uint { p.close(); 1 }
read(p *Box) uint:
 probe(p,finish(p))
""", allow_extra=("E132",)), [
        ("E130", (6, 2), (6, 8), (6, 10), view),
        ("E132", (6, 2), None, None, "cannot borrow value as mutable while also borrowed in the same call"),
    ]
    yield Case("copied_function", "ownership", "check", "pass", """first() int: 11
next() int: 17
mut slot=first
struct Guard: n int
Guard.close() uses state: slot=next
read(f fn() int,n int) int: f()
main() int uses state,mem:
 read(f=slot,n=Guard{1}.n)
"""), []
    # A stale capture belongs to the callee independently of the final argument.
    yield Case("external_callee", "ownership", "check", "err:E130", box + """read(p *Box) uint:
 f Fn(*Box) uint=|q| { p.n+q.n }
 p.close()
 f(p)
""", allow_extra=("E123",)), [
        ("E130", (6, 2), (4, 18), (5, 2), view), ("E123", (6, 4), None, (5, 2), owner),
    ]

    yield fixtures["identity_append"], []
    yield fixtures["identity_finish"], [conditional(14, "b"), closed(15, "b")]
    for kind in ("field", "pointer"):
        case = fixtures["relay_" + kind]
        yield case, relay(11)
        yield variant(case, kind + "_append", [("relay(s,finish)", "relay(s,append)")]), []
        yield variant(case, kind + "_other", [
            ("State: buf ", "State: buf,other "), (" s.buf.len", " s.other.len"),
        ]), []
        yield variant(case, kind + "_local", [
            ("relay(s,finish)", "cb=append\n relay(s,cb)"),
        ]), []
        yield variant(case, kind + "_rebound", [
            ("relay(s,finish)", "cb=append\n cb=finish\n relay(s,cb)"),
        ], "err:E123"), relay(13)

    maybe = fixtures["cleanup_maybe"]
    yield maybe, [conditional(13, "b")]
    yield fixtures["cleanup_always"], []
    yield variant(maybe, "both_arms", [(" if done: d(p)", " if done: d(p)\n else: d(p)")]), []
    yield variant(maybe, "early_exit", [
        (" if done: d(p)", " if done: return\n d(p)"),
    ], "err:E123"), [conditional(14, "b")]

    wrap = fixtures["wrap_double"]
    yield wrap, twice(9)
    yield variant(wrap, "forwarded_wrapper", [
        ("f() uses alloc:", "pass(w W) uses alloc: kill(w)\nf() uses alloc:"),
        (" kill(w)\n v.close()", " pass(w)\n v.close()"),
    ], "err:E123"), twice(10)
    watch = fixtures["wrap_cleanup"]
    yield watch, [conditional(11, "v"), issue(9, "cleanup of 'g' invalidated by mutation of 'v'", 11, 9)]
    yield variant(watch, "cleanup_ignores_pointer", [
        ("Watch.close(): _=p.len", "Watch.close(): _=42"),
    ], "err:E123"), [conditional(11, "v")]
    yield variant(watch, "cleanup_reads_other", [
        (" g=Watch{&v}", " u=vec.new<uint>()\n g=Watch{&u}"),
    ], "err:E123"), [conditional(12, "v")]

    payload = Case("catch_binding_shadow", "ownership", "check", "pass", """struct Owner: n uint
Owner.close(): n=0
fresh() uint!bad(Owner): fail bad(Owner{n=1})
dispose(staged *Owner):
 _=fresh() catch { bad(staged): { staged.close(); 0 } }
read() uint:
 owner=Owner{n=7}
 dispose(&owner)
 owner.n
""")
    yield payload, []
    shadowed = "bad(staged): { staged.close()"
    yield variant(payload, "catch_binding_renamed", [(shadowed, "bad(payload): { payload.close()")]), []
    yield variant(payload, "catch_binding_formal", [
        (shadowed, "bad(payload): { (*staged).close()"),
    ], "err:E123"), [closed(9, "owner")]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    pair, mode = parse_compilers(parser)
    failures = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_callback_closes_") as folder:
        for case, expected in samples(selfhost_only=len(pair) == 1):
            total += 1
            (Path(folder) / case.src_rel).write_text(case.code, encoding="utf-8")
            try:
                reports = [inspect(binary, folder, case) for binary in pair]
                for binary, (sites, local, _) in zip(pair, reports):
                    actual = [(*site, row["msg"]) for site, row in zip(sites, local)]
                    if actual != expected:
                        raise GateError(f"{binary.name} {actual} expected {expected}")
                if not matching_results([local for _, local, _ in reports]):
                    raise GateError("paired diagnostic mismatch")
            except GateError as error:
                print("FAIL", case.name, error)
                failures += 1
    print(f"Callback closes passed {total - failures}/{total} {mode} cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
