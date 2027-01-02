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
Entry.close() uses alloc: full.close()
"""

STORED_VIEW = """import std/str
import std/vec
save(s str, out *Vec<str>) uses alloc: out.push(s)
scan(n uint) uses alloc:
 buf=str.buf_new()
 rows=vec.new<str>()
 for i..n:
  buf.clear()
  save(buf.as_str(),&rows)
  _=rows.len
both(a,b str, out *Vec<str>) uses alloc { out.push(a); out.push(b) }
clear(a,b *str.Buf) { a.clear(); b.clear() }
ambiguous() uses alloc:
 a=str.buf_new()
 b=str.buf_new()
 rows=vec.new<str>()
 both(a.as_str(),b.as_str(),&rows)
 clear(&a,&b)
 _=rows.len
branch(flag bool) uses alloc:
 buf=str.buf_new()
 rows=vec.new<str>()
 if flag: rows.push(buf.as_str())
 else:
  rows.push(buf.as_str())
  buf.clear()
 _=rows.len
reopened(n uint) uses alloc:
 buf=str.buf_new()
 rows=vec.new<str>()
 rows.close()
 rows=vec.new<str>()
 for i..n:
  buf.clear()
  save(buf.as_str(),&rows)
  _=rows.len
"""
