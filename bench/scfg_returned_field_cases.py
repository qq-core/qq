"""Check addresses returned from a projected operand and loans with no exact path."""


def returned_field_cases():
    # Returning a field address keeps both the argument prefix and the callee's suffix.
    record = """import std/str
struct Leaf: text str.Buf
struct Pair: left,right Leaf
field(p *Pair) *str.Buf: &p.left.text
select(n int,p *Leaf) *str.Buf: &p.text
read() uses alloc:
 v=Pair{Leaf{str.buf_from("a")},Leaf{str.buf_from("b")}}
"""
    for case, call in (("nested", "field(&v)"), ("later", "select(1,&v.left)"),
                       ("named", "select(p=&v.left,n=1)")):
        source = record + f" p={call}\n"
        for side in ("left", "right"):
            # Restore the closed fields before the implicit drop of the whole pair.
            end = f' v.{side}.text.close()\n p.close()\n v.left.text=str.buf_from("d")\n'
            if side == "right":
                end += ' v.right.text=str.buf_from("e")\n'
            expected = (("E123", 10), ("E130", 10)) if side == "left" else ()
            yield f"returned_field_{case}_{side}", source + end, expected
    pads = ",".join(f"n{i}" for i in range(62))
    # Both positions share the overflow bit, but only one supplies the result.
    for slot, params, args in ((63, "p,q", "&v.left,&v.right"), (64, "q,p", "&v.right,&v.left")):
        wide = record.replace("select(n int,p *Leaf)", f"select({pads} int,{params} *Leaf)")
        wide += " p=select(" + "0," * 62 + args + ")\n"
        for side in ("left", "right"):
            end = f' v.{side}.text.close()\n p.push("c")\n v.{side}.text=str.buf_from("d")\n'
            expected = (("E130", 10),) if side == "left" else ()
            yield f"returned_field_wide_{slot}_{side}", wide + end, expected
    yield "returned_field_restore", record + """ p=field(&v)
 v.left.text.close()
 p.push("c")
 v.left.text=str.buf_from("d")
""", (("E130", 10),)
    for side in ("left", "right"):
        yield "returned_field_store_" + side, f"""import std/vec
struct Row: data Vec<int>
struct Sheet: left,right Row
field(p *Sheet) *Vec<int>: &p.left.data
read() uses alloc:
 a=vec.new<int>()
 a.push(1)
 v=Sheet{{Row{{a}},Row{{vec.new<int>()}}}}
 p=field(&v)
 v.{side}=Row{{vec.new<int>()}}
 p.push(2)
""", (("E130", 11),) if side == "left" else ()

    pair = """import std/str
struct Pair: left,right str.Buf
"""
    for kind, decl, expr in (
        ("receiver", "Pair.field() *str.Buf: &left", "v.field()"),
        ("deref", "Pair.field(i int) *str.Buf: &(*self).left", "v.field(1)"),
        ("statements", "get(i int,v *Pair) *str.Buf:\n _=i\n &v.left", "get(1,&v)"),
        ("forward", "get(v *Pair) *str.Buf: &v.left\npass(i int,v *Pair) *str.Buf: get(v)", "pass(1,&v)"),
        ("branch", "get(b bool,v *Pair) *str.Buf:\n if b: return &v.left\n &v.right", "get(flag,&v)"),
    ):
        start = pair + decl + f"""
read(flag bool) uses alloc:
 v=Pair{{str.buf_from("a"),str.buf_from("b")}}
 p={expr}
"""
        for side in ("left", "right") if kind in ("receiver", "deref") else ("left",):
            end = f' v.{side}.close()\n p.push("c")\n v.{side}=str.buf_from("d")\n'
            expected = (("E130", len(start.splitlines()) + 2),) if side == "left" else ()
            yield f"pointer_{kind}_{side}", start + end, expected

    # Field 63 overflows the first-parameter field mask.
    fields = ",".join(f"n{i}" for i in range(63))
    yield "pointer_wide_field", f"""import std/str
struct Row: {fields} uint,data str.Buf
get(p *Row) *str.Buf: &p.data
read() uses alloc:
 v=Row{{data=str.buf_from("a")}}
 p=get(&v)
 v.data.close()
 p.push("c")
 v.data=str.buf_from("d")
""", (("E130", 8),)

    # The later replacement still observes the partial close in every case.
    for kind, decl, arg in (
        ("direct", "", "&v.left[0]"),
        ("array", "get(n int,v *Pair) *str.Buf: &v.left[0]", "&v"),
        ("slice", "get(n int,v []str.Buf) *str.Buf: &v[0]", "v.left[:]"),
        ("dynamic", "get(n int,v *Pair) *str.Buf: &v.left[n]", "&v"),
        ("slice_dynamic", "get(n int,v []str.Buf) *str.Buf: &v[n]", "v.left[:]"),
    ):
        call = arg if kind == "direct" else f"get(0,{arg})"
        for index in (0, 1) if not kind.endswith("dynamic") else (0,):
            code = f"""import std/str
struct Pair: left str.Buf[2]
{decl}
read() uses alloc:
 v=Pair{{[str.buf_from("a"),str.buf_from("b")]}}
 p={call}
 v.left[{index}].close()
 p.push("c")
 v.left[{index}]=str.buf_from("d")
"""
            expected = (("E123", 9), ("E130", 8)) if index == 0 else (("E123", 9),)
            yield f"pointer_{kind}_{index}", code, expected

    # A window starts at the second element. Closing through a copy also closes that element.
    for index in (0, 1):
        code = f"""import std/str
struct Pair: left str.Buf[2]
get(v []str.Buf) *str.Buf: &v[0]
read() uses alloc:
 v=Pair{{[str.buf_from("a"),str.buf_from("b")]}}
 p=get(v.left[1:])
 q=p
 q.close()
 v.left[{index}].close()
 v.left[0]=str.buf_from("d")
"""
        expected = (("E123", 9), ("E123", 10)) if index else (("E123", 10),)
        yield f"pointer_window_copy_{index}", code, expected

    # One close has two possible targets. Its alternatives cannot close each other.
    for kind, alt in (("field", "z"), ("dynamic", "get(&v,i)")):
        code = f"""import std/str
struct Pair: left str.Buf[2],right str.Buf
at(v *Pair) *str.Buf: &v.left[0]
get(v *Pair,n int) *str.Buf: &v.left[n]
read(b bool,i int) uses alloc:
 v=Pair{{[str.buf_from("a"),str.buf_from("b")],str.buf_from("c")}}
 a=at(&v)
 z=&v.right
 q=a
 if b: q={alt}
 q.close()
 z.push("x")
 v.left[0]=str.buf_from("d")
"""
        if kind == "field":
            code += ' v.right=str.buf_from("e")\n'
        expected = (("E123", 13), ("E130", 12)) if kind == "field" else (("E123", 13),)
        yield f"pointer_join_{kind}", code, expected
    for kind, index in (("literal", "0"), ("runtime", "i")):
        for label, field in (("same", "text"), ("sibling", "other")):
            src = f"""import std/str
struct Leaf: text,other str.Buf
struct Pair: left Leaf[2]
get(v *Pair,i int) *Leaf: &v.left[{index}]
f(i int) uses alloc:
 v=Pair{{[Leaf{{str.buf_from("a"),str.buf_from("b")}},Leaf{{str.buf_from("c"),str.buf_from("d")}}]}}
 p=get(&v,i)
 p.text.close()
 v.left[1].{field}.close()
 v.left[0].text=str.buf_from("x")
"""
            # Replacing the first field still observes the earlier close through p.
            sites = (("E123", 10),)
            if kind == "runtime" and field == "text":
                sites = (("E123", 9), *sites)
            yield f"returned_element_{kind}_{label}", src, sites
    # Returning an element address through a slice keeps the borrow of the selected field.
    pair = """import std/str
struct Pair: left str.Buf[1],right str.Buf
get(p *[]str.Buf) *str.Buf: &(*p)[0]
"""
    param = pair + "use_returned(v *Pair) uses alloc:\n"
    local = pair + 'read() uses alloc:\n v=Pair{[str.buf_from("a")],str.buf_from("b")}\n'
    for label, action, restore in (
        ("close", "v.left[0].close()", ' v.left[0]=str.buf_from("d")\n'),
        ("sibling", "v.right.close()", ' v.right=str.buf_from("e")\n'),
        ("read", "_=v.left[0].len", ""),
    ):
        body = f""" s=v.left[:]
 p=get(&s)
 {action}
 p.push("c")
"""
        yield "slice_element_" + label, param + body, (("E130", 8),) if label == "close" else ()
        expected = (("E123", 10), ("E130", 9)) if label == "close" else ()
        yield "slice_element_local_" + label, local + body + restore, expected

    # Inline addresses still point into the source. The allocation moves with the owner.
    owner = """import std/vec
struct Page:
 count uint
 slots [2]uint
 data vec.Vec<uint>
Page.close() uses alloc: data.close()
Page.total() *uint: &count
Page.cell() *uint: &slots[1]
forward(p *vec.Vec<uint>) *vec.Vec<uint>: p
sample() uses alloc:
 page=Page{}
 page.data.push(7)
"""
    for name, borrow, read, expires in (
        ("field", "page.total()", "*v", True),
        ("array_cell", "page.cell()", "*v", True),
        ("array_slice", "page.slots[..]", "v[0]", True),
        ("forward_header", "forward(&page.data)", "v.len", True),
        ("element", "&page.data[0]", "*v", False),
        ("slice", "page.data[..]", "v[0]", False),
        ("method", "page.data.as_slice()", "v[0]", False),
    ):
        moved = owner + f" v={borrow}\n next=page\n"
        source = moved + f" _={read}\n next.close()\n"
        yield "owner_move_" + name, source, (("E130", 15),) if expires else ()
        if not expires:
            changed = moved + f" next.data.push(8)\n _={read}\n next.close()\n"
            yield "owner_move_write_" + name, changed, (("E130", 16),)

    # A callback can mutate the owner after its descriptor was selected.
    # An earlier return and a later assignment read different versions.
    for name, step, owner, field, overlaps in (
        ("early", " if done: return p\n p=Pair{p.b,c}", "left", "a", True),
        ("joined", " if done: p=Pair{p.b,c}", "right", "a", True),
        ("saved", " if done:\n  old=p\n  p=Pair{p.b,c}\n  return old", "right", "b", True),
        ("other", " if done: p=Pair{p.b,c}", "last", "a", False),
    ):
        source = f'''import std/str
struct Pair: a,b str
select(a,b,c str,done bool) Pair:
 p=Pair{{a,b}}
{step}
 p
visit(s *str,cb Fn() uint uses alloc) uint uses alloc: cb()+(*s).len
run(done bool) uint uses alloc:
 left=str.buf_from("west")
 right=str.buf_from("east")
 last=str.buf_from("north")
 a=left.as_str()
 b=right.as_str()
 c=last.as_str()
 result=select(a,b,c,done)
 visit(&result.{field},|| {{ {owner}.push("!"); 0 }})
'''
        sites = (("E132", len(source.splitlines())),) if overlaps else ()
        yield f"terminal_record_{name}", source, sites
