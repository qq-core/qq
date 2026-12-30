"""Check the writable slot and shared string backing of an addressed record copy."""


def retained_text_backings():
    types = """import std/vec
struct Row: name str, n uint
struct State: rows Vec<Row>, other str
struct Host: state *State
"""
    decl = "measure(s *State,r *Row) bool:\n"
    body = " s.rows.len>0&&s.other==r.name&&r.n!=0\n"
    copy = "probe(h *Host) bool:\n r=h.state.rows[0]\n"
    for name, call, conflict in (
        ("copied", "measure(h.state,&r)", False),
        ("named", "measure(r=&r,s=h.state)", False),
    ):
        yield "text_address_" + name, types + decl + body + copy + f" {call}\n", conflict
    direct = "probe(h *Host) bool:\n measure(h.state,&h.state.rows[0])\n"
    yield "text_address_element", types + decl + body + direct, True
    for name, param, compare, operand in (
        ("same", "q *Row", "r.n!=q.n", "&r"),
        ("parent", "q *uint", "r.n!=*q", "&r.n"),
    ):
        code = types + decl.replace("r *Row)", f"r *Row,{param})") + body.replace("r.n!=0", compare)
        yield "text_address_" + name, code + copy + f" measure(h.state,&r,{operand})\n", True
    defer = " defer { r.n+=1 }\n"
    yield "text_address_defer", types + decl + defer + body + copy + " measure(h.state,&r)\n", True
    yield "text_defer_element", types + decl + defer + body + direct, True
    pair = decl.replace("r *Row)", "r *Row,p *uint)") + defer + body.replace("r.n!=0", "r.n!=*p")
    yield "text_defer_member", types + pair + copy + " measure(h.state,&r,&r.n)\n", True
    replace = 'replace(r *Row) uint { r.name="next"; 1 }\n'
    nested = types + decl.replace("r *Row)", "r *Row,n uint)") + body.replace("r.n!=0", "r.n!=n") + replace
    yield "text_address_nested", nested + copy + " measure(h.state,&r,replace(&r))\n", True
    pointer = types.replace("n uint", "n *uint") + decl + body.replace("r.n!=0", "*r.n!=0")
    yield "text_address_pointer", pointer + copy + " measure(h.state,&r)\n", True
    byte_state = types.replace("other str", "other bytes")
    mutation = " s.other[0]=65\n r.name[0]==65\n"
    caller = "probe(h *Host) bool:\n r=Row{h.state.other[..] as str,7}\n measure(h.state,&r)\n"
    yield "text_address_write_backing", byte_state + decl + mutation + caller, True
    delayed = mutation.replace("s.other[0]=65", "defer { s.other[0]=65 }")
    yield "text_defer_backing", byte_state + decl + delayed + caller, True

    shadow = """import std/vec
struct Log: lines Vec<str>
Log.append(self str) uses alloc: lines.push(self)
Log.relay(self *Log) uses alloc: lines.push(self.lines[0])
Log.repeat(self *Log) uses alloc: self.lines.push(self.lines[0])
"""
    yield "text_shadow_parameter", shadow, [("E132", 5, 35), ("E130", 5, 35)]

    yield from retained_map_keys()


def retained_map_keys():
    helper = """import std/map
struct Row: name str
add(m *map.StrMap,k str) uses alloc:
 m.set(k,1)
"""
    probe = "probe(r *Row) uses alloc:\n m=map.str_new()\n"
    call = " add(&m,r.name)\n"
    yield "map_key_repeat", helper + probe + call * 2, False
    named = " if r.name.len>0: add(k=r.name,m=&m)\n"
    yield "map_key_join", helper + probe + named + call, False
    yield "map_key_size", """import std/map
struct Row: name str
seen(m *map.StrMap,k str) bool uses alloc:
 n=m.len
 m.set(k,1)
 m.len==n
probe(r *Row) uses alloc:
 use m=map.str_with_cap(4)
 if m.len==0: m.reserve(8)
 _=seen(&m,r.name)
 _=seen(&m,r.name)
""", False
    for name, first in (
        ("saved", " p=&m\n add(p,r.name)\n"),
        ("iterator", call + " _=m.iter()\n"),
    ):
        yield "map_key_" + name, helper + probe + first + call, True
    defer = helper + " defer { m.set(k,2) }\n"
    yield "map_key_defer", defer + probe + call * 2, True
    overlap = helper.replace("k str)", "k str,b *map.StrMap)").replace("k,1", "k,b.len")
    yield "map_key_same", overlap + probe + " add(&m,r.name,&m)\n", True
    yield "map_key_lifetime", helper + """probe(x bytes) uses alloc:
 m=map.str_new()
 add(&m,x[..] as str)
 x[0]=1
 _=m.get("a")
""", [("E130", 9, 4)]
