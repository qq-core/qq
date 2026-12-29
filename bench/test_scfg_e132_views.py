"""Check byte windows and string views used by a reader."""


def byte_reads():
    yield from text_reads()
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
