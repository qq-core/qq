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
    replace = 'replace(r *Row) uint { r.name="next"; 1 }\n'
    nested = types + decl.replace("r *Row)", "r *Row,n uint)") + body.replace("r.n!=0", "r.n!=n") + replace
    yield "text_address_nested", nested + copy + " measure(h.state,&r,replace(&r))\n", True
    pointer = types.replace("n uint", "n *uint") + decl + body.replace("r.n!=0", "*r.n!=0")
    yield "text_address_pointer", pointer + copy + " measure(h.state,&r)\n", True
    byte_state = types.replace("other str", "other bytes")
    mutation = " s.other[0]=65\n r.name[0]==65\n"
    caller = "probe(h *Host) bool:\n r=Row{h.state.other[..] as str,7}\n measure(h.state,&r)\n"
    yield "text_address_write_backing", byte_state + decl + mutation + caller, True
