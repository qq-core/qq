"""Check which storage a single record assignment can change."""


def record_stores():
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
