"""Check which storage a single record assignment can change."""


def record_stores():
    yield from receiver_text()
    yield from word_rows()
    shared = """struct Dst: s const []byte
put(d *Dst,v const []byte): d.s=v
struct Box: data byte[3]
struct Iter: base const *Box,done bool
Box.iter() Iter: Iter{base=self done=false}
Iter.next() ?const []byte:
 if done: return none
 done=true
 base.data[..]
save(d *Dst,xs const *Box):
 for v in xs.iter(): put(d,v)
"""
    yield "record_slice", shared, False
    method = shared.replace("put(d *Dst,v const []byte): d.s", "Dst.put(v const []byte): s")
    yield "record_method", method.replace("put(d,v)", "d.put(v)"), False
    head = shared.split("struct Box")[0]
    yield "record_same", head + "f(d *Dst): put(d,d.s)\n", (12,)
    parent = head.replace("s const []byte", "s const []byte,data byte[2]")
    yield "record_parent", parent + "f(d *Dst): put(d,d.data[..])\n", (12,)
    retained = head + """change(dst []byte,s const []byte): dst[0]=s[0]
f(d *Dst,x []byte):
 put(d,x)
 put(v=x,d=d)
 change(x,d.s)
"""
    for ty in ("byte", "word"):
        yield "record_retained_" + ty, retained.replace("byte", ty), True
    hidden = """struct Dst: s const []byte,slot []byte
put(d *Dst,v const []byte) { d.slot[0]=v[0]; d.s=v }
f(d *Dst,x []byte):
 d.slot=x
 put(d,x)
"""
    yield "record_hidden", hidden, True
    yield "record_through", hidden.replace("; d.s=v", ""), True

    tag = """import std/vec
struct View: p *uint,tag uint
set(w *View,v const *Vec<uint>) uint { w.tag=2; v.len }
probe(v *Vec<uint>) uint:
 w=View{p=&v[0] tag=1}
 set(&w,v)
"""
    yield "record_result", tag, False
    yield "record_return", tag.replace("; v.len", "; return v.len"), False
    method = tag.replace("set(w *View,", "View.set(").replace("w.tag=2", "tag=2")
    yield "record_method_result", method.replace("set(&w,v)", "w.set(v)"), False
    yield "record_through_result", tag.replace("w.tag=2", "*w.p=2"), True
    yield "record_extra", tag.replace("w.tag=2", "w.tag=2; *w.p=3"), True
    yield "record_deferred", tag.replace("w.tag=2", "defer {*w.p=2}; w.tag=2"), True
    helper = "read(w *View) uint { *w.p=3; 1 }\n"
    effect = tag.replace("set(w", helper + "set(w")
    yield "record_return_write", effect.replace("; v.len", "; read(w)"), True
    yield "record_index_write", effect.replace("; v.len", "; v[read(w)]"), True


def word_rows():
    # A stored label can already borrow the other table when the helper starts.
    rows = """import std/bytes
import std/vec
struct Row: label str, tag word
struct Table: rows Vec<Row>
"""
    yield "receiver_word_row", rows + """struct Scope: src *Table, rows Vec<Row>
Scope.add(label str) uses alloc:
 rows.push(Row{=label})
bind(s *Scope) uses alloc mem:
 s.src.rows[0].label=bytes.u32_le_view((&s.rows[0].tag)[..1])
 append(s)
append(s *Scope) uses alloc:
 s.add(s.src.rows[0].label)
""", True
    tables = """struct Output: rows Vec<Row>
struct Pair: dst *Output, src *Table
move_rows(dst,src *Vec<Row>) uses alloc:
 dst.extend_slice(src[..])
 src.truncate(0)
"""
    call = """append(p *Pair) uses alloc:
 move_rows(&p.dst.rows,&p.src.rows)
"""
    bind = """bind(p *Pair) uses alloc:
 p.src.rows[0].label=bytes.u32_le_view(p.dst.rows[0].tag[..])
 append(p)
"""
    yield "sibling_word_rows", rows.replace("tag word", "tag word[1]") + tables + bind + call, True
    yield "sibling_numeric_rows", rows.replace("tag word", "tag uint") + tables + call, False


def receiver_text():
    # A whole loan and the source field both describe the copied label.
    decl = """import std/vec
struct Name: label str, id uint
struct Source: list Vec<Name>
struct Scope: src *Source, names Vec<Name>, n uint{fields}
Scope.define(label str,id uint,mark bool=false) uses alloc:
 {effect}n++
 names.push(Name{{label id}})
f(s *Scope,b bool) uses alloc:
"""
    source, target = "s.src.list[0]", "s.names[0]"
    method = " s.define(a.label,1)"
    row = "s.src.list[s.n+1]"
    for name, field, setup, call, bad in (
        ("direct", "", "", f" s.define({source}.label,1)", False),
        ("saved", "", f" a={source}", method, False),
        ("named", "", f" a={source}", " s.define(id=1,label=a.label)", False),
        ("forward", "", " o=s.src\n a=o.list[0]", " s.define(a.label,1,true)", False),
        ("offset", "", f" a={row}", " s.define(a.label,a.id)", False),
        ("indexed_id", "", "", f" s.define({row}.label,s.src.list[s.n].id)", False),
        ("same_offset", "", "", " s.define(s.names[s.n+1].label,1)", True),
        ("same", "", "", f" s.define({target}.label,1)", True),
        ("same_saved", "", f" a={target}", method, True),
        ("rebind", "", f" a={source}\n if b: a={target}", method, True),
        ("join", "", f" a=if b: {source} else: {target}", method, True),
        ("replace", "", f" a={source}\n a.label={target}.label", method, True),
        ("parent", ", parent *Scope", " a=s.parent.names[0]", method, True),
    ):
        code = decl.format(fields=field, effect="")
        yield "receiver_text_" + name, code + (setup + "\n" if setup else "") + call + "\n", bad
    for name, extra, field, effect in (
        ("defer", "", "", "defer { src.list.clear() }"),
        ("clear", "", "", "src.list.clear()"),
        ("bytes", "import std/str\n", ", buf str.Buf", "buf.clear()"),
        ("nested", "struct Owner: buf Vec<uint>\n", ", rows Vec<Owner>", "rows.clear()"),
    ):
        code = decl.format(fields=field, effect=effect + "\n ")
        yield "receiver_text_" + name, code.replace("struct Name:", extra + "struct Name:") + (
            f" s.define({source}.label,1)\n"
        ), True
    base = decl.format(fields="", effect="")
    pointer = decl.format(fields=", other *Source", effect="").replace(
        "list Vec<Name>", "list Vec<Name>, cursor uint\nSource.at() uint: cursor"
    )
    through = pointer + " o=s.src\n o.cursor=o.at()+1\n"
    label = " s.define(o.list[o.cursor+1].label,o.cursor)\n"
    yield "receiver_text_pointer", through + label, False
    yield "receiver_text_pointer_rebound", through + " if b: o=s.other\n" + label, True
    yield "receiver_text_pointer_address", through + " p=&o\n _=p\n" + label, True
    embed = base.replace("list Vec<Name>", "scope Scope")
    mid = "struct Mid: scope Scope\n"
    for name, code, path in (
        ("inline", embed, "s.src.scope"),
        ("const", embed.replace("src *Source", "src const *Source"), "s.src.scope"),
        ("nested", embed.replace("scope Scope", "mid Mid"), "s.src.mid.scope"),
        ("indirect", embed.replace("scope Scope", "mid *Mid"), "s.src.mid.scope"),
    ):
        if ".mid." in path:
            code = code.replace("struct Source", mid + "struct Source")
        yield "receiver_embed_" + name, code + f" s.define({path}.names[0].label,1)\n", True
    yield "receiver_embed_saved", embed + " a=s.src.scope.names[0]\n" + method + "\n", True
    call = f" s.define({source}.label,1)\n"
    wide = ",".join("f" + str(i) for i in range(63)) + " uint, "
    yield "receiver_text_wide", base.replace("src *Source", wide + "src *Source") + call, True
    change = "Scope.change() uint uses alloc { src.list.clear();0 }\n"
    nested = base.replace("f(s *", change + "f(s *")
    yield "receiver_text_nested_write", nested + call.replace(",1)", ",s.change())"), True
    indexed = nested + " a=s.src.list[s.change()+1]\n" + method + "\n"
    yield "receiver_text_index_write", indexed, [
        ("E130", 10, 4), ("E132", 10, 4), ("E130", 11, 11), ("E132", 11, 2),
    ]
    more = base.replace("mark bool=false", "other str").replace(" n++", " names.push(Name{label=other id})")
    yield "receiver_text_two_inputs", more + call.replace(",1)", ',1,"x")'), True

    yield "receiver_text_whole", """import std/vec
struct Name: label str
struct Source: list Vec<Name>
struct Scope: src *Source, name str
Scope.assign(label str): *self=Scope{src,label}
f(s *Scope):
 s.assign(s.src.list[0].label)
""", True
