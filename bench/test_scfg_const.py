#!/usr/bin/env python3
"""Check that const validation preserves writes, exports and loan diagnostics."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .safety_cfg_cutover import ROOT, check_report
else:
    from safety_cfg_cutover import ROOT, check_report


def cell_cases():
    sync = """import std/cell
import std/vec
struct Entry: n uint, items vec.Vec<uint>
struct Owner: shared cell.SyncCell<Entry>, plain Entry
Owner.bump() uses alloc: trust { p=shared.as_ptr(); a=p; a.n++; a.items.push(1) }
Owner.forward() uses alloc: bump()
"""
    yield "sync_interior", sync + "check(x const *Owner) uses alloc { x.bump(); x.forward() }\n", []
    yield "sync_other_writes", sync + """Owner.mix() uses alloc { bump(); plain.n++ }
Owner.select(k bool):
 trust:
  p=shared.as_ptr()
  if k: p=&plain
  p.n++
Owner.step():
 trust:
  p=shared.as_ptr()
  for _..2:
   p.n++
   p=&plain
Owner.alias():
 trust:
  p=shared.as_ptr()
  q=&p
  *q=&plain
  p.n++
Owner.capture():
 trust:
  p=shared.as_ptr()
  plain_ptr=&plain
  rebind=|| { p=plain_ptr }
  rebind()
  p.n++
Owner.release() uses alloc: trust { p=shared.as_ptr(); p.items.close() }
Owner.raw(): trust { p=shared.as_ptr(); q=p.items.ptr; q[0]=1 }
Owner.leak() *Entry: trust { shared.as_ptr() }
Owner.exported(out **Entry): trust { *out=shared.as_ptr() }
check(x const *Owner, out **Entry) uses alloc:
 x.mix()
 x.select(true)
 x.step()
 x.alias()
 x.capture()
 x.release()
 x.raw()
 p=x.leak()
 _=p.n
 x.exported(out)
""", [("E114", line, 2) for line in range(37, 44)] + [("E114", 44, 4), ("E114", 46, 2)]
    yield "sync_lookalike", """struct SyncCell<T>: item T
SyncCell<T>.as_ptr() *T: &item
struct Row: n uint
struct Owner: data SyncCell<Row>
Owner.bump(): trust { p=data.as_ptr(); p.n++ }
check(x const *Owner): x.bump()
""", [("E114", 6, 24)]
    yield "sync_loan", """import std/cell
struct Entry: n uint
struct Owner: shared cell.SyncCell<Entry>
Owner.bump(): trust { p=shared.as_ptr(); p.n++ }
Owner.close(): bump()
check():
 v=Owner{trust { cell.sync_cell(Entry{1}) }}
 p=trust { v.shared.as_ptr() }
 v.close()
 _=p.n
""", [("E130", 10, 4)]

    wrapper = """import std/cell
struct Wrap: n cell.Cell<uint>, k uint
Wrap.inc(): n.set(n.get()+1)
Wrap.outer(): inc()
Wrap.exchange(other const *cell.Cell<uint>): n.swap(other)
Wrap.plain(): k++
Wrap.mix() { inc(); k++ }
Wrap.rebind(): n=cell.new(1 as uint)
check(x const *Wrap, y const *cell.Cell<uint>):
"""
    yield "shared", wrapper + " x.inc()\n x.outer()\n x.exchange(y)\n _=y.replace(2)\n", []
    yield "mixed", wrapper + " x.inc()\n x.plain()\n x.mix()\n x.outer()\n x.rebind()\n", [("E114", line, 2) for line in (11, 12, 14)]
    yield "lookalike", """struct Cell<T>: n T
Cell<T>.set(v T): n=v
Cell<T>.replace(v T) T { old=n; n=v; old }
Cell<T>.swap(y *Cell<T>) { t=n; n=y.n; y.n=t }
check(x const *Cell<uint>, y *Cell<uint>):
 x.set(2)
 _=x.replace(3)
 x.swap(y)
""", [("E114", 6, 2), ("E114", 7, 4), ("E114", 8, 2)]
    yield "owning", """import std/cell
struct Item: n uint
Item.close(): n=0
check(p const *cell.Cell<Item>):
 p.set(Item{1})
 use old=p.replace(Item{2})
 _=old.n
""", []

    handles = """import std/cell
struct Box: item cell.Cell<uint>
consume(b Box): _=b
check():
 b=Box{cell.new<uint>(1)}
 d=cell.new<uint>(2)
 p=&b.item
 q=&b.item
 r=&d
 d.swap(p)
 p.swap(p)
 _=p.replace(3)
 q.set(4)
"""
    yield "projected", handles + " _=q.get()\n _=r.get()\n", []
    yield "moved_box", handles + " consume(b)\n _=r.get()\n _=q.get()\n", [("E130", 16, 4)]
    yield "moved_other", handles + " _=cell.into_inner(d)\n _=q.get()\n _=r.get()\n", [("E130", 16, 4)]
    yield "same_name", """struct Cell<T>: n T
Cell<T>.swap(y *Cell<T>) { t=n; n=y.n; y.n=t }
check():
 x=Cell<uint>{1}
 x.swap(&x)
""", [("E132", 5, 2)]


def shared_clone_cases():
    yield "shared_lock_contents", """import std/par
struct State: total par.SharedLock<uint>
State.bump() uses sync: total.mutate(|v| {*v+=1})
update(s par.Shared<State>) uint uses alloc sync:
 p=s.as_ref()
 p.total.set(1)
 p.total.mutate(|v| {*v+=1})
 p.bump()
 p.total.wait_while(|v| *v==0)
 n=p.total.with_mut(|v| {*v+=1;*v})
 n+p.total.with(|v| *v)
""", []
    yield "shared_lock_handles", """import std/par
struct SharedLock<T>: item T
SharedLock<T>.set(x T): item=x
consume(h,k const *par.SharedLock<uint>,other const *SharedLock<uint>) uses alloc sync:
 h.close()
 _=k.take_last()
 other.set(1)
""", [("E114", 5, 2), ("E114", 6, 4), ("E114", 7, 2)]
    yield "shared_clone", """import std/par

struct Holder: shared par.Shared<uint>, locked par.SharedLock<uint>
Holder.clone() Holder uses sync: Holder{shared=shared.clone(), locked=locked.clone()}
Holder.close() uses alloc sync { shared.close(); locked.close() }
copy(from const *Holder) Holder uses sync: from.clone()

main() uses alloc sync:
 from=Holder{shared=par.shared<uint>(7), locked=par.shared_lock<uint>(9)}
 owned=copy(&from)
 from.close()
 assert(owned.shared.get()==7 && owned.locked.get()==9)
""", []
    yield "context_clone_import", """import std/context
main() uses alloc sync:
 ctx=context.background()
 assert(!ctx.is_canceled())
""", []
    yield "shared_clone_lookalike", """struct Shared<T>: p *T
Shared<T>.clone() Shared<T>: Shared<T>{=p}
copy(x const *Shared<uint>) Shared<uint>: x.clone()
""", [("E114", 3, 43)]
    yield "shared_clone_plain_copy", """import std/par
copy(x const *par.Shared<uint>) par.Shared<uint>: *x
""", [("E114", 2, 51)]
    yield "shared_clone_non_send", """import std/par
copy(v const *par.Shared<str>) par.Shared<str> uses sync: v.clone()
main(): _=0
""", [("E114", 2, 59)]
    yield "oneshot_const_clone", """import std/par
copy(x const *par.OneShot<uint>) par.OneShot<uint> uses sync: x.clone()
""", [("E114", 2, 63)]
    yield "shared_clone_temporary_view", """import std/par
read(v par.Shared<uint>) const *uint uses alloc sync: v.clone().as_ref()
main(): _=0
""", [("E122", 2, 1)]


def extraction_cases():
    field = """import std/str
struct Slot: data str.Buf
"""
    yield "addressed_store", """struct Row: x uint
bad(a []Row) *Row:
 tmp Row[1]
 tmp[0]=Row{1}
 a=tmp[..]
 (&a[0]).x=2
 &a[0]
""", [("E122", 2, 1)]
    yield "addressed_element", field + "read(a []Slot,i uint) str: (&a[i]).data.as_str()\n", []
    yield "addressed_local", field + """read() str uses alloc:
 b=Slot{str.buf_from("owned")}
 (&b).data.as_str()
""", [("E122", 3, 1)]
    yield "addressed_stale", field + """read(a []Slot,i uint) uint:
 x=(&a[i]).data.as_str()
 a[i].data.clear()
 x.len
""", [("E130", 6, 2)]
    vector = "import std/vec\n" + field + "struct Box: slots vec.Vec<Slot>\n"
    yield "addressed_owner", vector + """owned(b Box,i uint) str uses alloc: (&b.slots[i]).data.as_str()
""", [("E122", 5, 1)]
    yield "addressed_table", vector + """Box.read(i uint) str: (&slots[i]).data.as_str()
Box.removed(i uint) uint uses alloc:
 x=(&slots[i]).data.as_str()
 slots.clear()
 x.len
""", [("E130", 9, 2)]
    yield "slot_results", """import std/cell
import std/str
import std/vec
struct Row: name str
read() uint uses alloc:
 b=str.buf_from("x"); v=vec.new<Row>()
 v.push(Row{b.as_str()})
 r=v.swap_remove(0)
 c=cell.new(vec.new<byte>())
 bytes=c.replace(vec.new<byte>())
 r.name.len+bytes.len
stale() uint uses alloc:
 b=str.buf_from("x"); v=vec.new<str>()
 v.push(b.as_str())
 s=v.swap_remove(0)
 b.push("y")
 s.len
shared() uint uses alloc:
 x uint=1; v=vec.new<*uint>()
 v.push(&x)
 p=v.swap_remove(0)
 x++
 *p
owned() uint uses alloc:
 c=cell.new(str.buf_from("old"))
 b=c.replace(str.buf_from("new"))
 saved=b.as_str()
 b.clear()
 saved.len
""", [("E130", 17, 2), ("E130", 23, 3), ("E130", 29, 2)]
    yield "slot_lookalikes", """struct Cell<T>: value T
Cell<T>.replace(v T) T:
 trust { old=load(&value); store(&value,v); old }
struct Vec<T>: ptr *T, len uint
Vec<T>.swap_remove(i uint) T:
 assert(i<len); len--
 trust { p=ptr+i*T.size; x=load(p); if i<len: *p=load(ptr+len*T.size); x }
read(v *Vec<str>,c *Cell<str>) str: c.replace(v.swap_remove(0))
""", [("E130", 2, 1), ("E130", 5, 1)]


def copy_cases():
    setter = """struct Row: name str
Row.set(value str): name=value
struct Holder: row Row
Row.copy(h Holder): h.row.set(name)
Row.publish(h Holder,out *Row):
 h.row.set(name)
 out.set(h.row.name)
"""
    yield "inline_destination", setter + "check(r const *Row,h Holder): r.copy(h)\n", []
    yield "forwarded_destination", setter + "check(r const *Row,h Holder,out *Row): r.publish(h,out)\n", [("E114", 8, 40)]
    yield from shared_clone_cases()
    yield "index_pointer", """struct Pool: data byte[1]
Pool.bytes() *byte uses mem: data.ptr
Pool.close(): data[0]=0
letter(out *Pool) str uses mem:
 p=out.bytes()
 p[0]='A'
 p[..1] as str
closed() uint uses mem:
 out=Pool{}
 s=letter(&out)
 out.close()
 s.len
escaped() str uses mem:
 a byte[1]
 p=a.ptr
 p[0]='A'
 p[..1] as str
""", [("E122", 13, 1), ("E130", 12, 2)]
    yield "index_owner", """import std/str
read() uint uses alloc mem:
 a=str.buf_from("a")
 b=str.buf_from("b")
 p=a.ptr
 p[0]='A'
 s=p[..1] as str
 b.clear()
 _=s.len
 a.clear()
 s.len
""", [("E130", 11, 2)]

    upload = """struct Row: n uint
struct Rec: n Row
struct List: items []Rec
List.read() []Rec: items
struct Ctx: buffer uint
Ctx.submit(data []Rec):
 trust { memcpy(buffer as *byte,data.ptr as const *byte,data.len*Rec.size) }
Ctx.draw(list const *List): submit(list.read())
"""
    yield "record_copy", upload, []
    yield "fixed_width", upload.replace("Rec.size", "8"), []
    yield "wrong_width", upload.replace("Rec.size", "16"), [("E114", 8, 36)]
    yield "view_element", upload.replace("n Row", "n *uint"), [("E114", 8, 36)]
    other = upload.replace("data.len", "other.len").replace("buffer uint", "buffer uint, other []Rec")
    yield "wrong_slice", other, [("E114", 8, 36)]
    for name, write in (("export", "saved=data"), ("mutate", "data[0].n.n=42")):
        body = upload.replace("buffer uint", "buffer uint, saved []Rec")
        yield name, body.replace(" trust", " " + write + "\n trust"), [("E114", 9, 36)]
    arena = """struct Pool: slots Vec<*byte>
Pool.bytes(n uint) *byte uses alloc:
 trust arena:
  p = alloc(n)
  slots.push(p)
  slots[slots.len-1]
Pool.dup(s str) str uses alloc:
 p=bytes(s.len)
 trust:
  memcpy(p,s.ptr,s.len)
  p[..s.len] as str
f(out *Pool) str uses alloc:
 b byte[2]=[65,66]
 out.dup(b as str)
"""
    yield "arena_payload", arena, []
    retained = arena.replace("slots Vec<*byte>", "slots Vec<*byte>, saved str").replace(
        " p=bytes(s.len)", " saved=s\n p=bytes(s.len)")
    yield "arena_saved_source", retained, [("E122", 15, 2)]
    yield "arena_returns_input", arena.replace("p[..s.len] as str", "s"), [("E122", 12, 1), ("E122", 14, 2)]
    for name, write in (("store", "store((out as uint + n) as *str,s)"),
                        ("copy", "memcpy((out as uint + n) as *byte,&s as const *byte,str.size)")):
        yield "address_" + name, f"""write(out *str,s str,n uint) uses mem:
 {write}
run(out *str) uses mem:
 b byte[2]=[65,66]
 write(out,b as str,0)
""", [("E122", 5, 2)]
    yield "descriptor_bytes", """cp(dst *byte,src []byte) uses mem: memcpy(dst,src.ptr as const *byte,src.len)
copy(dst *str) uses mem:
 b byte[32]
 s=b[..]
 a byte[16]
 memcpy(a.ptr,&s as const *byte,16)
 cp(dst as *byte,a[..])
""", [("E122", 7, 2)]


def buffer_copies():
    copy = """import std/str
append(out *str.Buf,s str) uses alloc:
 if s.len==0 { src=0; _=src; return }
 out.reserve(s.len)
 trust:
  dst=out.ptr
  src=s.ptr as const *byte
  if s.len>1 { out.reserve(s.len); dst=out.ptr }
  memcpy(dst+out.len,src,s.len)
  out.len+=s.len
example() uses alloc:
 out=str.buf_new()
 inp=str.buf_from("xx")
 append(&out,inp.as_str())
 inp.close()
 assert(out.as_str()=="xx")
"""
    yield "buffer_bytes", copy, []
    live = copy.replace(" append(&out", " old=out.as_str()\n append(&out").replace(" inp.close()", " _=old.len\n inp.close()")
    yield "buffer_previous_view", live, [("E130", 16, 4)]
    retained = copy.replace("  out.len+=s.len", "  out.ptr=src as *byte\n  out.len=s.len")
    yield "buffer_retains_source", retained, [("E130", 17, 9)]
    yield from byte_sink()


def byte_sink():
    reader = """import std/bytes
struct Reader: data str, pos uint
Reader.copy(dst bytes):
 _=bytes.copy_slice(dst,data[pos..])
 pos++
Reader.read(dst bytes): copy(dst)
check():
 r=Reader{"abc",0}
 dst byte[16]
 r.read(dst[..])
 r.read(dst[..])
"""
    yield "byte_sink", reader + ' assert((dst[..2] as str)=="bc")\n', []
    local = "  dst byte[16]\n  _=dst[0]\n"
    shadow = reader.replace(" pos++", " if pos==0:\n" + local + " pos++")
    yield "reader_shadow", shadow.replace("check():", "check(dst uint):\n _=dst"), []
    packed = reader.replace(" _=bytes.copy_slice(dst,data[pos..])",
                            " s=data\n trust { memcpy(dst.ptr,&s as const *byte,str.size) }")
    yield "packed_descriptor", packed, [("E132", 12, 2)]
    named = reader.replace("dst bytes", "dst []byte").replace("Reader.copy(", "pump(src str,").replace(
        "dst,data[pos..])\n pos++", "dst,src)").replace(" copy(dst)", "\n pump(dst=dst,src=data[pos..])\n pos++")
    yield "named_output", named, []
    saved = named.replace("pos uint", "pos uint, kept bytes").replace('{"abc",0}', '{data="abc",pos=0}')
    saved = saved.replace("src str,dst", "src str,target *bytes,dst").replace(" _=bytes.", " *target=dst\n _=bytes.")
    yield "saved_output", saved.replace("pump(dst=", "pump(target=&kept,dst="), [("E132", 7, 2), ("E132", 13, 2)]

    reader = """import std/bytes: copy_slice
struct Reader: data byte[16]
struct Input: data byte[16],pos uint
drain(src const []byte,pos *uint,dst bytes) uint:
 n=copy_slice(dst,src[*pos..])
 *pos+=n
 n
Input.transfer(dst []byte,skip bool) uint!empty:
 if skip: fail empty
 n=drain(dst=dst,src=data[..],pos=&pos)
 if pos==16 {data[0]=0;pos=0}
 n
Input.read(dst []byte) uint!empty: transfer(dst,false)?
Reader.fill(src *Input) uint: src.read(self.data[..]) !_: return 0
twice(src *Input) byte:
 r Reader
 _=r.fill(src)
"""
    yield "refill", reader + " _=r.fill(src)\n r.data[0]\n", []
    for name, place in (("input", "src"), ("output", "r")):
        old = reader.replace(" r Reader", f" r Reader\n saved={place}.data[..]")
        yield "refill_old_" + name, old + " saved[0]\n", [("E130", 19, 2)]
    unpack = " extract(r.data[..])\nextract(dst bytes) byte: trust { (*(dst.ptr as *str))[0] }\n"
    yield "refill_unpack", reader + unpack, [("E130", 18, 10)]
    close = " r.data[0]\nReader.close(): trust { _=(*(data.ptr as *str)).len }\n"
    yield "refill_owner", reader + close, [("E130", 18, 2)]
    packed = reader.replace(" n=copy_slice(dst,src[*pos..])",
                            " v=src\n trust { memcpy(dst.ptr,&v as const *byte,str.size) }\n n=16")
    yield "refill_packed", packed + " r.data[0]\n", [("E130", 20, 2)]
    retained = reader.replace("pos uint", "pos uint,saved bytes").replace(" if skip", " saved=dst\n if skip")
    yield "refill_escaping", retained + " 0\n", [("E122", 18, 4)]


JSON_BUFFER_WRITES = """import std/html
import std/json
import std/str
render(key,value str) str.Buf uses alloc:
 out=str.buf_from("{")
 json.push_kv_str(&out,true,key,value)
 out.push_byte('}')
 html.push_escaped(&out,key)
 html.push_escaped(&out,value)
 out
"""


CHAN_SLOTS = """import std/sync
main() int uses alloc sync:
 q=sync.chan<uint>(1)
 if !q.send(7): return 1
 if (q.recv()??0)!=7: return 2
 0
"""


def use_field_qualifiers():
    source = """struct Row: n uint
check(use row {parameter}*Row,other {local}*Row):
 row {local}*Row=other
 n+=1
 _=row.n
"""
    yield "use_mutable_parameter", source.format(parameter="", local="const "), []
    yield "use_const_parameter", source.format(parameter="const ", local=""), [("E114", 4, 2)]
    explicit = source.format(parameter="", local="const ").replace(" n+=1", " with row\n n+=1")
    yield "with_const_local", explicit, [("E114", 5, 2)]


def validate(binary, path):
    result = subprocess.run([binary, "check", "--json", "--safety-cfg-cutover", path],
                            env=dict(os.environ, QQ_STD=str(ROOT / "std")), cwd=ROOT,
                            text=True, capture_output=True, timeout=30)
    data = json.loads(result.stdout)
    rows = check_report(data, result.returncode, require_solver_work=True)
    marker = data["safety_cfg_cutover"]
    if marker.get("summaries_converged") is not True:
        raise AssertionError((binary, path, marker))
    return sorted((row["file"], row["code"], row["line"], row["col"]) for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_const_", dir=ROOT / "target") as folder:
        paths = [(Path("std/cell.qq"), [])]
        cases = (*cell_cases(), *extraction_cases(), *copy_cases(), *buffer_copies(), *use_field_qualifiers())
        for name, source, positions in cases:
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            paths.append((path.relative_to(ROOT), positions))
        chan = Path(folder) / "chan_slots.qq"
        chan.write_text(CHAN_SLOTS)
        paths.append((chan.relative_to(ROOT), []))
        writer = Path(folder) / "json_buffer_writes.qq"
        writer.write_text(JSON_BUFFER_WRITES)
        paths.append((writer.relative_to(ROOT), []))
        failures = 0
        for path, positions in paths:
            expected = [(str(path), *location) for location in positions]
            actual = [validate(binary, path) for binary in binaries]
            if path == chan.relative_to(ROOT):
                # The channel case scopes findings to its callers and std/sync.
                files = {str(path), "std/sync.qq"}
                actual = [[row for row in rows if row[0] in files] for rows in actual]
            if path == writer.relative_to(ROOT) and actual[0] == actual[1]:
                # Check the writer's callers and keep parity for imported diagnostics.
                actual = [[row for row in rows if row[0] == str(path)] for rows in actual]
            if actual != [expected, expected]:
                failures += 1
                print("FAIL", path, expected, actual)
    print(f"Const cutover passed {len(paths) - failures}/{len(paths)} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
