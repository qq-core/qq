"""Check byte windows and string views used by a reader."""


def byte_reads():
    yield from text_reads()
    yield from optional_reads()
    yield from scalar_loops()
    plain = """import std/bytes
struct Table: data byte[16]
Table.mark(s const []byte): data[0]=s[1]
Table.update():
 a byte[16]
 _=bytes.copy_slice(a[..],data[..])
"""
    call = " mark(a[..])\n"
    saved = " v=a[..]\n mark(v)\n"
    yield "bytes_inline", plain + call, False
    yield "bytes_saved", plain + saved, False
    yield "bytes_overlap", plain + saved.replace("v=a", "v=data"), True
    rebound = saved.replace(" mark(v)", " if a[0]>0: v=data[..]\n mark(v)")
    yield "bytes_rebound", plain + rebound, True
    named = plain.replace("(s const", "(offset uint,s const").replace("s[1]", "s[offset]")
    yield "bytes_named", named + " mark(s=a[..],offset=1)\n", False
    nested = plain.replace("Table.update()", "Table.stop() uint:\n data[1]=1\n 2\nTable.update()")
    yield "bytes_bound", nested + " mark(a[..stop()])\n", [("E130", 10, 7), ("E132", 10, 7)]
    for name, read in (
        ("address", "_=&s[0]"),
        ("unpack", "trust { _=(*(s.ptr as const *str)).len }"),
        ("reslice", "_=s[..]"),
    ):
        consumer = plain.replace(": data[0]=s[1]", ":\n data[0]=s[1]\n " + read)
        yield "bytes_" + name, consumer + call, True
    text = plain.replace("s const []byte", "s str")
    helpers = "first(s str) byte: s[1]\nsize(s str) byte: s.len as byte\n"
    for index, expr in enumerate(("first(s)+size(s)", "size(s)+first(s)")):
        relay = text.replace("s[1]", expr).replace("Table.mark", helpers + "Table.mark")
        for storage in ("a", "data"):
            source = relay + f" v={storage}[..] as str\n mark(v)\n"
            yield f"bytes_forward_{index}_{storage}", source, storage == "data"


def text_reads():
    row = "struct Row: name str, offset uint\n"
    reader = """suffix(r *Row) str: r.name[r.offset..]
same(r *Row,n str) bool: suffix(r)==n
probe(r *Row) bool:
 same(r,r.name)
"""
    yield "text_nested", row + reader, False
    yield "text_prefix", row + reader.replace("suffix(r)==n", "r.name[..r.offset]==n"), False
    saved = reader.replace(" suffix(r)==n", "\n s=suffix(r)\n s==n")
    yield "text_saved", row + saved.replace("same(r,r.name)", "same(n=r.name,r=r)"), False
    step = "step(r *Row) uint { defer { r.offset++ }; 0 }\n"
    for side, span in (("start", "step(r).."), ("end", "..step(r)")):
        yield "text_bound_" + side, row + step + reader.replace("r.offset..", span), True
    for label, stmt in (("defer", "defer { r.offset++ }"), ("iteration", "for x in [r]: x.offset++")):
        yield "text_" + label, row + reader.replace(": r.name[", f":\n {stmt}\n r.name["), True
    returned = reader.replace("bool: suffix(r)==n", "str: if n.len>1: suffix(r) else: n")
    yield "text_returned", row + returned.replace("probe(r *Row) bool", "probe(r *Row) str"), True
    yield "text_caller", row + reader.replace("same(r,r.name)", "same(r,suffix(r))"), True


def scalar_loops():
    source = """struct Row: name str,limit uint,ids uint[2]
same(r *Row,name str) bool:
 for b in name:
  if b==r.limit: return true
 false
probe(r *Row) bool:
 same(r,r.name)
"""
    yield "loop_text", source, False
    array = source.replace("b in name", "i,b in r.ids if i<name.len")
    yield "loop_filtered", array, False
    yield "loop_bytes", source.replace("name str", "name const []byte"), False
    yield "loop_write", source.replace("return true", "r.limit++"), True
    effect = "keep(r *Row) bool { defer { r.limit++ }; true }\n"
    yield "loop_filter_write", effect + array.replace("i<name.len", "keep(r)"), True
    step = "step(r *Row) str { r.limit++; r.name }\n"
    yield "loop_source_write", step + source.replace("in name", "in step(r)"), True
    linked = source.replace("ids uint[2]", "ids []*uint").replace("in name", "in r.ids")
    yield "loop_pointers", linked.replace("b==r.limit", "*b==r.limit"), True
    vec = "import std/vec\n" + source.replace("uint[2]", "vec.Vec<uint>")
    indexed = vec.replace("in name", "in r.ids")
    yield "loop_vector", indexed, False
    body = "if b!=name.len: continue\n  if b==r.limit: break\n  return true"
    walk = indexed.replace("if b==r.limit: return true", body)
    yield "loop_jumps", walk, False
    yield "loop_jump_write", walk.replace("return true", "r.limit++"), True
    counter = "struct Counter: n uint\nCounter.next() ?uint { n++; none }\n"
    iterated = source.replace("ids uint[2]", "ids Counter").replace("in name", "in r.ids")
    yield "loop_method", counter + iterated, True


def optional_reads():
    table = """struct Entry: tag str, n uint
struct Table: rows Entry[2],name str,pos uint
Table.find(key str) ?Entry:
 for i..2:
  row=rows[i]
  if row.tag==key: return row
 none
"""
    read = """same(t *Table,k str) bool:
 item=t.find(k) else return false
 item.n==t.pos
probe(t *Table) bool:
 same(t,t.name)
"""
    yield "opt_record", table + read, False
    value = " item=t.find(k) else return false\n item.n==t.pos"
    branch = read.replace(value, " if item=t.find(k): return item.n==t.pos\n false")
    yield "opt_branch", table + branch, False
    for ty, field, rhs in (("uint", "n", "t.pos"), ("str", "tag", "k")):
        lookup = table.replace("?Entry", "?" + ty).replace("return row", "return row." + field)
        yield "opt_" + ty, lookup + read.replace("item.n==t.pos", "item==" + rhs), False
    yield "opt_lookup_write", table.replace("for i..2", "defer { pos++ }\n for i..2") + read, True
    write = branch.replace(": return item.n==t.pos", " { t.pos++;return item.n==t.pos }")
    yield "opt_success_write", table + write, True
    fallback = read.replace("else return false", "else { t.pos++;return false }")
    yield "opt_fallback_write", table + fallback, True
    yield "opt_pointer", table.replace(", n uint", ", n uint, p *uint") + read, True
    outer = read.replace("bool:", "?uint:").replace(value, " item=t.find(k) else return none\n item.n")
    yield "opt_result", table + outer, True
