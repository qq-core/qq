"""A byte window reads its own storage, even if its contents came from another array."""


def byte_reads():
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
