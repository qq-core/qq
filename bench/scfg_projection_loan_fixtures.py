"""Cutover fixtures for loans through stored and projected values."""


def storage_cases():
    yield from sibling_calls()
    yield from sibling_call_arguments()

    # A new array starts empty on each iteration. Views copied outside the array stay live.
    views = """put(msg str,out []str): out[0]=msg
read():
 src byte[1]
"""
    fill = "  put(src as str,a[..])\n"
    loop = views + " for i..2:\n  a str[1]\n" + fill
    read = "  _=a[0].len\n"
    write = "  src[0]=1\n"
    yield "empty_view_fresh", loop + read + write, []
    yield "empty_view_stale", loop + write + read, [("E130", (8, 5), (6, 7), (7, 3))]
    outer = views + " a str[1]\n" + fill[1:] + " for i..2:\n"
    yield "empty_view_outer", outer + read + write, [("E130", (7, 5), (5, 6), (8, 3))]
    saved = views + " v=\"\"\n for i..2:\n  a str[1]\n  if i>0: _=v.len\n"
    yield "empty_view_saved", saved + fill + "  v=a[0]\n" + write, [("E130", (7, 13), (8, 7), (10, 3))]

    # A pointer slot is local even when the record it addresses is allocated.
    job = """struct Job: result uint
struct Ticket: box *byte, result *uint
ticket(flag bool) Ticket uses alloc:
 j=trust { alloc(Job.size) as *Job }
 j.result=7
"""
    ticket = " Ticket{box=trust { j as *byte } result=&j.result}\n"
    yield "heap_field", job + ticket, []
    yield "heap_slot", job.replace("result *uint", "result **Job") + ticket.replace("&j.result", "&j"), [
        ("E122", (3, 1), (6, 41), (3, 1))]
    yield "heap_rebound", job + " tmp Job\n if flag: j=&tmp\n" + ticket, [
        ("E122", (3, 1), (7, 13), (3, 1))]
    yield "heap_mutated", job + " field=&j.result\n j.result=8\n" + ticket.replace("&j.result", "field"), [
        ("E130", (8, 41), (6, 8), (7, 2)), ("E130", (3, 1), (6, 8), (7, 2)), ("E122", (3, 1), (6, 8), (3, 1))]

    # The result slot can hold a pointer. Only the untouched slot has no payload.
    slot = """import std/mem
struct Job: result mem.Uninit<*uint>
struct Ticket: box *byte, result *mem.Uninit<*uint>
ticket() Ticket uses alloc:
 j=trust { alloc(Job.size) as *Job }
"""
    yield "heap_uninit", slot + ticket, []
    yield "heap_written", slot + " x=7\n j.result.write(&x)\n" + ticket, [
        ("E122", (4, 1), (8, 41), (4, 1))]

    header = """struct R: n uint
R.close(): _=n
struct Pair: left,right R
struct Holder: slot *R
"""
    yield "optional_pointer", """struct Box: data byte[1]
text(b *Box) []byte { b.data[0]='x'; b.data[..] }
f(p ?*Box) uint: if b=p: text(b).len else: 0
""", []

    # Taking a field address and reading a stored pointer must select the same owner.
    for field in ("left", "right"):
        expected = [("E123", (line, 4), None, (line - 1, 2)) for line in (9, 14)] if field == "left" else []
        yield "project_" + field, header + f"""project(o *Pair):
 q=o; p=&q
 h=Holder{{&(*p).left}}
 h.slot.close()
 _=o.{field}.n
read(o *Pair):
 h=Holder{{&o.left}}; q=&h; p=&q
 other=Holder{{(*p).slot}}
 other.slot.close()
 _=o.{field}.n
""", expected

    # A taken value keeps its own loan when the slot is reused with a different backing.
    uninit_payload = """import std/mem
struct Owner: p *byte
Owner.close() uses alloc: trust { free(p) }
Owner.view() const *byte: p
new() Owner uses alloc mem:
 p=trust { alloc(1) }
 *p=7
 Owner{p}
struct Payload: owner Owner, saved const *byte
Payload.close() uses alloc: owner.close()
"""
    for slot, record in (("slot", False), ("s.first", True)):
        source = uninit_payload + ("struct Slots: first,second mem.Uninit<Payload>\n" if record else "")
        source += "main() byte uses alloc mem:\n b=new()\n spare=new()\n"
        source += (" s=Slots{mem.uninit<Payload>(),mem.uninit<Payload>()}\n" if record
                   else " slot=mem.uninit<Payload>()\n")
        write = f" {slot}.write(Payload{{owner=new(), saved=b.view()}})\n"
        source += write + f" use out={slot}.take()\n"
        line = len(source.splitlines())
        case = "uninit_field" if record else "uninit_local"
        yield case + "_stale", source + " b.close()\n *out.saved\n", [
            ("E130", (line + 2, 3), (line - 1, write.index("b.view()") + 1), (line + 1, 2))]
        rewrite = write.replace("b.view()", "spare.view()") + f" use second={slot}.take()\n"
        yield case + "_rewrite", source + rewrite + " spare.close()\n *out.saved\n", []

    # Returned bytes follow each possible record, including a constructor with no field loans.
    row = """import std/str
struct Row: first,other str
Row.get() str: first
wrap(p *Row) str: p.get()
make(s str) Row: Row{first=s}
f(flag bool) uint uses alloc:
 a=str.buf_from("x")
 b=str.buf_from("y")
"""
    pair = "x=Row{first=a.as_str() other=b.as_str()}"
    choice = "x=Row{first=a.as_str()}; y=Row{first=b.as_str()}"
    for name, source, mutate, binding in (
        ("selected", pair, "a", 14), ("sibling", pair, "b", 0),
        ("literal", 'x=Row{first="x" other=b.as_str()}', "b", 0),
        ("constructor", "s=a.as_str(); x=make(s); x.other=s", "a", 4),
        ("either_a", choice, "a", 14), ("either_b", choice, "b", 39),
    ):
        choose = "; if flag: p=&y" if source == choice else ""
        expected = [("E130", (13, 2), (9, binding), (12, 2))] if binding else []
        yield "returned_string_" + name, row + f""" {source}
 p=&x{choose}
 v=wrap(p)
 {mutate}.clear()
 v.len
""", expected

    # The address refers to the pointer slot. Replacing it must leave the old pointee live.
    yield "replace_field", header + """run(o,m *Pair):
 h=Holder{&o.left}; q=&h; p=&q
 addr=&(*p).slot
 *addr=&m.right
 h.slot.close()
 _=o.left.n
 _=m.right.n
""", [("E123", (11, 4), None, (9, 2))]
    # Moving the payload does not borrow the slot if the payload is Send.
    uninit_pointer_take_result = """import std/mem
import std/str
struct Ticket<T>: slot *mem.Uninit<T>
Ticket.take(replacement *mem.Uninit<T>) T uses mem:
 out=slot.take()
 slot=replacement
 out
f(ticket *Ticket<{ty}>, replacement *mem.Uninit<{ty}>) {ty} uses mem: ticket.take(replacement)
"""
    # The implicit return repeats the read of out at the function declaration.
    for ty, sites in (("str.Buf", []), ("*byte", [("E130", (7, 2), (5, 6), (6, 2))])):
        name = "owned" if ty == "str.Buf" else "borrowed"
        yield "uninit_pointer_take_" + name, uninit_pointer_take_result.format(ty=ty), sites

    # Loading the pointer first makes the field address independent of a later slot rebind.
    yield "replace_prefix", header + """run(o,m *Pair):
 q=o; p=&q
 h=Holder{&(*p).left}
 q=m
 h.slot.close()
 _=m.left.n
 _=o.left.n
""", [("E123", (11, 4), None, (9, 2))]
    yield "stale_prefix", """struct P: a,b uint
run(o,m *P):
 q=o; p=&q
 q=m
 _=&(*p).a
""", [("E130", (5, 7), (3, 9), (4, 2))]

    for root in "om":
        for field in "ab":
            expected = [("E130", (7, 5), (5, 4), (6, 2))] if field == "a" else []
            yield "branch_" + root + field, f"""struct P: a,b uint
run(o,m *P,c bool):
 q=o; r=m; p=&q
 if c: p=&r
 h=&(*p).a
 {root}.{field}=7
 _=*h
""", expected

    # Entry writes preserve the table pointer. Loans of the entry and later table replacements still matter.
    for name, init, after, read, expected in (
        ("cast", "e=ents as *uint", "", "e[(i<<2)+3]=7", []),
        ("typed", "e=ents", "", "e[i].hash=7", []),
        ("entry", "e=ents as *uint; loan=&ents[i]", "", "_=e[0]; _=loan.key", [("E130", (6, 12), (4, 24), (5, 2))]),
        ("payload", "e=ents[i].key", "", "_=e.len", [("E130", (6, 4), (4, 4), (5, 2))]),
        ("join", "e=ents; if b: e=&ents[i]", "", "_=e.key", [("E130", (6, 4), (4, 18), (5, 2))]),
        ("replace", "e=ents as *uint", "; ents=other", "_=e[0]", [("E130", (6, 4), (4, 4), (5, 17))]),
    ):
        yield "indexed_" + name, f"""struct Slot: key str, value,hash uint
struct Table: ents *Slot
Table.fill(i uint,k str,other *Slot,b bool) uses mem:
 {init}
 ents[i].key=k{after}
 {read}
""", expected


def sibling_calls():
    # A caller can store a view beside its owner. Check the order of the
    # callee's reads and writes, including the path through a second helper.
    text = """import std/str
struct Text: b str.Buf, s str
"""
    helpers = """struct Wrapped: ref *Text, s str
own(w *Wrapped) uint: w.s.len
read_s(x *Text) uint: x.s.len
update(x *Text) uint:
 x.b.clear()
 x.s.len
before(x *Text) uint:
 n=x.s.len
 x.b.clear()
 n
refresh(x *Text) uint:
 x.b.clear()
 x.s=x.b.as_str()
 x.s.len
Text.size_s() uint: s.len
relay(n uint,x *Text) uint: x.size_s()+n
local(x *Text) uint:
 p=x
 read_s(p)
forward(x *Text) uint: update(x)
choose(x *Text,k bool=false) uint:
 if k: return x.s.len
 x.b.clear()
 0
select(k bool,x *Text) uint: choose(x,!k)
change(x *Text,k,write bool) uint:
 if write: k=true
 if k: return x.s.len
 0
join(x *Text,k bool) uint:
 x.b.clear()
 if k: x.s="new"
 x.s.len
again(x *Text,k bool) uint: relay_next(x,k)
relay_next(x *Text,k bool) uint:
 if k: return again(x,false)
 read_s(x)
check(k bool) uint uses alloc:
 x=Text{str.buf_from("abc"),""}
 x.s=x.b.as_str()
"""
    base = text + helpers
    bound = len(base.splitlines())
    clear = " x.b.clear()\n"
    for name, setup, call, mutation in (
        ("live", "", "read_s(&x)", None),
        ("prior", clear, "read_s(&x)", (1, 2)),
        ("inside", "", "update(&x)", (1, 2)),
        ("ordered", "", "before(&x)", None),
        ("next", " _=before(&x)\n", "read_s(&x)", (1, 4)),
        ("refresh_live", "", "refresh(&x)", None),
        ("refresh", clear, "refresh(&x)", None),
        ("named", clear, "relay(x=&x,n=1)", (1, 2)),
        ("forward", "", "forward(&x)", (1, 2)),
        ("separate", "", "choose(&x,k)", None),
        ("omitted", clear, "choose(&x)", None),
        ("forward_false", clear, "select(x=&x,k=true)", None),
        ("forward_true", clear, "select(x=&x,k=false)", (1, 2)),
        ("reassigned", clear, "change(&x,false,k)", (1, 2)),
        ("join", "", "join(&x,k)", (1, 2)),
        ("copied_param", clear, "local(&x)", (1, 2)),
        ("alias", " p=&x\n" + clear, "read_s(p)", (2, 2)),
        ("recursive", clear, "again(&x,k)", (1, 2)),
        ("wrapper", ' w=Wrapped{&x,"safe"}\n' + clear, "own(&w)", None),
        ("referent", ' w=Wrapped{&x,"safe"}\n' + clear, "read_s(w.ref)", (2, 2)),
    ):
        source = base + setup + f" {call}\n"
        sites = []
        if mutation:
            offset, col = mutation
            sites = [("E130", (len(source.splitlines()), 2), (bound, 6), (bound + offset, col))]
        yield "sibling_call_" + name, source, sites

    line = bound + 2
    # Repeated calls share the incoming loan. Only reachable reads contribute sites.
    for name, calls, columns in (
        ("columns", "read_s(&x)+read_s(&x)", (2, 13)),
        ("mixed", "choose(&x,false)+choose(&x,true)+choose(&x,k)", (19, 35)),
        ("reversed", "choose(&x,true)+choose(&x,false)", (2,)),
    ):
        yield "sibling_call_" + name, base + clear + f" {calls}\n", [
            ("E130", (line, col), (bound, 6), (bound + 1, 2)) for col in columns
        ]

    # Project the owner and the view through the same argument prefix.
    pair = text + """struct Pair: left Text, right Text
show(x *Text) uint: x.s.len
check() uint uses alloc:
 x=Pair{Text{str.buf_from("left"),""},Text{str.buf_from("right"),""}}
 x.left.s=x.left.b.as_str()
 x.right.s=x.right.b.as_str()
 x.left.b.clear()
"""
    for field in ("left", "right"):
        sites = [("E130", (10, 2), (7, 11), (9, 2))] if field == "left" else []
        yield "sibling_call_" + field, pair + f" show(&x.{field})\n", sites

    # The outer and inner records use identical field numbers. A read through
    # the wrapper may only see a change to the wrapper's own inline array.
    inline = """struct Item: b byte[3], s const []byte
struct Wrapper: b byte[3], s const []byte, ref *Item
Wrapper.size_s() uint: s.len
Wrapper.relay() uint: size_s()
check(k bool) uint:
 x=Item{}
 x.s=x.b[..]
 a=Wrapper{ref=&x}
 b=Wrapper{ref=&x}
 a.s=a.b[..]
 b.s=b.b[..]
 p=if k: &a else: &b
"""
    for field in ("x", "a"):
        sites = [("E130", (14, 2), (10, 6), (13, 2))] if field == "a" else []
        yield "sibling_call_joined_" + field, inline + f" {field}.b[0]=1\n p.relay()\n", sites

    # Field 31 needs an extended path even when its outer record is field zero.
    wide = ", ".join(f"pad{i} uint" for i in range(31))
    for written in ("saved", "other"):
        text = f"""struct Row: {wide}, saved byte[3], other byte[3]
struct Text: row Row, s const []byte
Text.save(): s=row.saved[..]
Text.read() uint:
 row.{written}[0]=1
 s.len
"""
        # A receiver prefix must survive when composing two extended field paths.
        for name, receiver, prefix in (("wide", "Text", ""), ("nested", "Outer", "text.")):
            source = text
            if prefix:
                source += "struct Outer: n uint, text Text\n"
            source += f"{receiver}.demo() uint:\n {prefix}save()\n {prefix}read()\n"
            line = len(source.splitlines())
            sites = [("E130", (line, 2), (line - 1, 2), (line, 2))] if written == "saved" else []
            yield f"sibling_call_{name}_{written}", source, sites

    # A summary names the outer record for both sources. Only the original
    # inline field can invalidate the saved view.
    for kind, storage, view, read, write in (
        ("buffer", "str.Buf", "str", ".as_str()", ".clear()"),
        ("array", "byte[3]", "const []byte", "[..]", "[0]=1"),
    ):
        left, right = f"p.left{read}", f"p.right{read}"
        for name, value, selected in (
            ("left", f"s={left}", ("left",)),
            ("right", f"self.s=self.{right}", ("right",)),
            ("choice", f"s=if k: {left} else: {right}", ("left", "right")),
            ("same", f"s=if k: {left} else: {left}", ("left",)),
            ("constant", f"s=if false: {left} else: {right}", ("right",)),
            ("match", f"s=match k {{true: {left}, _: {right}}}", ("left", "right")),
        ):
            for changed in ("left", "right"):
                program = f"""import std/str
struct Pair: left {storage}, right {storage}
struct Text: p Pair, s {view}
Text.save(k bool): {value}
Text.read() uint:
 p.{changed}{write}
 s.len
Text.demo(k bool) uint:
 save(k)
 read()
"""
                sites = [("E130", (10, 2), (9, 2), (10, 2))] if changed in selected else []
                yield f"sibling_call_{kind}_{name}_{changed}", program, sites


def sibling_call_arguments():
    # Preserve an incoming view when a later argument mutates its sibling.
    text = """import std/str
struct Text: b str.Buf, s str
"""
    nested = """use_both(s str,n uint) uint: s.len+n
clear_num(b *str.Buf) uint:
 b.clear()
 0
read(x *Text,n *str.Buf) uint: use_both(x.s,clear_num({}))
check(n *str.Buf) uint uses alloc:
"""
    bind = """ x=Text{str.buf_from("abc"),""}
 x.s=x.b.as_str()
"""
    for key, change in (("same", "&x.b"), ("other", "n")):
        source = text + nested.format(change) + bind + " read(&x,n)\n"
        yield "sibling_argument_" + key, source, [("E130", (11, 2), (10, 6), (11, 2))] if key == "same" else []

    # An unknown callback may read a stale field. A const parameter with
    # a live view permits the read without assuming a write.
    targets = """inspect(x const *Text) uint: x.s.len
write(x *Text) uint:
 x.b.clear()
 x.s.len
readonly() fn(const *Text) uint: inspect
callback() fn(*Text) uint: write
"""
    for key, qualifier, setup in (
        ("live", "const ", ""),
        ("stale", "const ", " x.b.clear()\n"),
        ("write", "", ""),
        ("rebound", "", ' x.s="ok"\n'),
    ):
        prefix = text + targets + f"check(f fn({qualifier}*Text) uint) uint uses alloc:\n" + bind
        line = len(prefix.splitlines())
        source = prefix + setup + " f(&x)\n"
        sites = [("E130", (len(source.splitlines()), 2), (line, 6), (line + 1, 2))] if key in ("stale", "write") else []
        yield "sibling_callback_" + key, source, sites

    for kind, decl, initial, write in (
        ("string", text.replace("s str", "s ?str"), bind.replace(',""', ',none'), "b.clear()"),
        ("slice", "struct Text: b byte[3], s ?const []byte\n", " x Text\n x.s=x.b[..]\n", "b[0]=1"),
    ):
        for key, prior, inside in (
            ("prior", f" x.{write}\n", ""),
            ("inside", "", f" x.{write}\n"),
            ("replace", f" x.{write}\n", " x.s=none\n"),
        ):
            prefix = decl + "read(x *Text) uint:\n" + inside + " s=x.s else return 0\n s.len\n"
            prefix += "check() uint uses alloc:\n" + initial
            line = len(prefix.splitlines())
            source = prefix + prior + " read(&x)\n"
            sites = [] if key == "replace" else [("E130", (len(source.splitlines()), 2), (line, 6), (line + 1, 2))]
            yield f"sibling_optional_{kind}_{key}", source, sites
