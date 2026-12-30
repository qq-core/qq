"""Source fixtures for projected ownership diagnostics."""

PROJECTED = """import std/str
import std/vec
struct Row: b str.Buf
borrowed() uses alloc:
 xs=vec.new<Row>()
 xs.push(Row{str.buf_from("x")})
 r=xs.ref_mut(0)
 r.b.close()
removed() uses alloc:
 xs=vec.new<Row>()
 xs.push(Row{str.buf_from("x")})
 r=xs.swap_remove(0)
 r.b.close()
explicit() uses alloc:
 b=str.buf_from("a")
 b.close()
 b.close()
managed() uses alloc:
 use xs=vec.new<Row>()
 xs.push(Row{str.buf_from("x")})
 r=xs.ref_mut(0)
 r.b.close()
struct Job: a,b str.Buf
read(job Job) uint uses alloc:
 x=job.a
 x.len
"""

DEFERRED_RECEIVER = """struct Item: n uint
Item.close(): n=0
f(a,b *Item):
 p=a
 defer p.close()
 p=b
"""

ITERATOR_FIELD_MOVE = """import std/str
import std/vec
struct Entry: full str.Buf
collect(found vec.Vec<Entry>) uses alloc:
 out=vec.new<str.Buf>()
 for item in found.into_iter():
  out.push(item.full)
Entry.finish() str.Buf uses alloc:
 _=self.full.len
 full
"""
