# SPDX-License-Identifier: Apache-2.0
"""An owning return can still refer to storage in the method receiver."""

import argparse
import json
from collections import Counter
from pathlib import Path
import tempfile

from scfg_test_args import matching_results, parse_compilers
from test_scfg_cutover_gate import ROOT, check
from test_scfg_named_local_view import REPAIR


def projected_owner_cases():
    # The payload and its enclosing record use separate field numbers.
    prefix = """import std/par
import std/vec
struct Batch: rows vec.Vec<uint>,serial uint
struct Frame: gate par.SharedLock<Batch>,revision uint
sample(input par.Shared<Frame>) uint uses alloc sync:
 handle=input.clone()
 frame=handle.as_ref()
 guard=frame.gate.lock()
 writer=guard.as_mut()
"""
    assign = " writer.serial=7\n"
    grow = " writer.rows.reserve(16)\n"
    end = " guard.close()\n frame.revision\n"
    yield "projected_assign", prefix + assign + end, None
    yield "projected_grow", prefix + grow + end, None
    yield "projected_slice", prefix + " view=writer.rows.as_slice()\n" + grow + """ size=view.len
 guard.close()
 size+frame.revision
""", ("E130", 12, 7)
    yield "projected_guard_closed", prefix + assign + """ guard.close()
 writer.serial
""", ("E130", 12, 2)
    yield "projected_handle_closed", prefix + grow + """ guard.close()
 handle.close()
 frame.revision
""", ("E130", 13, 2)
    yield "projected_nested", """import std/par
import std/vec
struct Store<T>: items vec.Vec<T>
Store<T>.grow() uses alloc: items.reserve(16)
struct Batch: serial uint,rows Store<uint>
struct Layer: gate par.SharedLock<Batch>
struct Frame: revision uint,layer Layer
sample(input par.Shared<Frame>) uint uses alloc sync:
 handle=input.clone()
 frame=handle.as_ref()
 guard=frame.layer.gate.lock()
 writer=guard.as_mut()
 prev=frame.revision
 writer.rows.grow()
 guard.close()
 prev+frame.revision
""", None


def cases():
    prefix = """mut tally=0 as uint
struct View: field *uint
View.close() uses state: tally+=1
Record.close() uses state: tally+=1
"""
    inline = prefix + """struct Record: left,right uint
Record.at() View: View{&right}
"""
    local = inline + """sample() uint uses state:
 r=Record{1,2}
 v=r.at()
"""
    for name, write in (("close", "r.close()"), ("replace", "r=Record{3,4}"),
                        ("selected", "r.right=3"), ("sibling", "r.left=3")):
        yield name, local + f" {write}\n *v.field\n", None if name == "sibling" else ("E130", 11, 3)
    yield "return_local", inline + """sample() View uses state:
 r=Record{1,2}
 r.at()
""", ("E122", 7, 1)
    yield "through_pointer", inline + """sample() uint uses state:
 r=Record{1,2}
 p=&r
 v=p.at()
 r.right=3
 *v.field
""", ("E130", 12, 3)
    pointer = """struct View: field *uint
struct Record: value *uint
View.close(): _=field
read(p *uint): _=*p
Record.close(): read(value)
Record.at() View: View{value}
"""
    yield "pointer_return", pointer + """sample(n *uint) View:
 r=Record{n}
 r.at()
""", ("E122", 7, 1)
    yield "pointer_close", pointer + """sample(n *uint) uint:
 r=Record{n}
 v=r.at()
 r.close()
 *v.field
""", ("E130", 11, 3)
    # Interface dispatch here has one implementation. Library inputs also admit external methods.
    yield "caller_interface", pointer + """iface Access: at() View
sample(r *Record) View:
 handle Access=r
 handle.at()
main() {}
""", None

    yield "local_interface", pointer + """iface Access: at() View
sample(n *uint) View:
 r=Record{n}
 handle Access=&r
 handle.at()
main() {}
""", ("E122", 8, 1)
    yield "argument", pointer + """Record.choose(p *uint) View: View{p}
sample(n,p *uint) View:
 r=Record{n}
 r.choose(p)
""", None

    # Transferring a container detaches the old slot but preserves element loans.
    moved = """import std/vec
import std/str
sample() uint uses alloc:
 use pool=str.buf_from("payload")
 use src=vec.new<str>()
 src.push(pool.as_str())
 use item=src.take()
"""
    for name, write in (("slot", 'src.push("other")'), ("payload", "pool.clear()")):
        yield name, moved + f" {write}\n item[0].len\n", None if name == "slot" else ("E130", 9, 2)

    yield "caller_field", inline + """struct Pair: item Record
sample(pair *Pair) View uses state:
 p=pair
 p.item.at()
""", None
    yield "external_sibling", prefix + """struct Record: n uint, other *uint
Record.at() View: View{&n}
sample(p *uint) View uses state:
 r=Record{1,p}
 r.at()
""", ("E122", 7, 1)
    access = inline + """iface Access: at() View
sample() uint uses state:
 r=Record{1,2}
 handle Access=&r
 v=handle.at()
"""
    for field in ("left", "right"):
        yield "interface_" + field, access + f" r.{field}=3\n *v.field\nmain() {{}}\n", (
            ("E130", 13, 3) if field == "right" else None
        )

    arena = """import std/mem
struct View: text str
View.close(): _=text
struct Record: a mem.Arena
Record.at() View uses alloc: View{a.dup("sample")??""}
"""
    yield "arena_reset", arena + """sample() uint uses alloc:
 r=Record{mem.arena_new(64)}
 v=r.at()
 r.a.reset()
 v.text.len
""", ("E130", 10, 2)
    yield "arena_return", arena + """sample() View uses alloc:
 r=Record{mem.arena_new(64)}
 r.at()
""", ("E122", 6, 1)

    payload = """struct View: field *uint
View.close(): _=field
"""
    plain = payload + """struct Data: p *uint
Data.at() View: View{p}
wrap(p *uint) Data: Data{p}
"""
    yield "temporary_forward", plain + """sample(p *uint) View:
 wrap(p).at()
""", None
    yield "address_forward", plain + """sample(p *uint) View:
 r=wrap(p)
 ptr=&r
 ptr.at()
""", None
    for method in ("take()", "replace(View{other})"):
        yield ("box_" + method.split("(")[0],
               "import std/box\n" + payload + f"""sample(input,other *uint) uint uses alloc:
 slot=box.new(View{{input}})
 item=slot.{method}
 slot.close()
 *item.field
""", None)
    yield "old_payload", "import std/box\n" + payload + """sample(other *uint) View uses alloc:
 back=1 as uint
 slot=box.new(View{&back})
 slot.replace(View{other})
""", ("E122", 4, 1)
    slot = "import std/mem\n" + payload
    yield "init_local", slot + """sample() View uses mem:
 back=1 as uint
 item=mem.init(View{&back})
 item.take()
""", ("E122", 4, 1)
    yield "address_take", slot + """sample(input *uint) View uses mem:
 item=mem.init(View{input})
 p=&item
 p.take()
""", None
    yield "address_write", slot + """sample() uint uses mem:
 back=1 as uint
 item=mem.uninit<View>()
 item.write(View{&back})
 p=&item
 v=p.take()
 back=2
 *v.field
""", ("E130", 11, 3)

    outer = slot + "struct Outer: v mem.Uninit<View>\n"
    yield "slot_in_parent", outer + """sample() View uses mem:
 back=1 as uint
 obj=Outer{mem.init(View{&back})}
 p=&obj
 p.v.take()
""", ("E122", 5, 1)
    yield "projected_write", outer + """sample() uint uses mem:
 back=1 as uint
 obj=Outer{mem.uninit<View>()}
 obj.v.write(View{&back})
 p=&obj.v
 v=p.take()
 back=2
 *v.field
""", ("E130", 12, 3)

    guard = """import std/par
import std/vec
struct Inbox: pending vec.Vec<uint>
sample() uint uses alloc sync:
 inbox=par.shared_lock(Inbox{})
 guard=inbox.lock()
"""
    take = " batch=guard.as_mut().pending.take()\n"
    end = " guard.close()\n batch.len\n"
    yield "guard_transfer", guard + take + " guard.set(Inbox{})\n" + end, None
    push = " writer=guard.as_mut()\n writer.pending.push(1)\n"
    yield "guard_saved_pointer", guard + push + " guard.close()\n 0\n", None
    yield "saved_writer_observer", guard + " before=guard.as_mut()\n" + push + """ n=before.pending.len
 guard.close()
 n
""", ("E130", 10, 4)
    yield "prior_observer", guard + " before=guard.as_mut()\n" + take + """ n=before.pending.len
 guard.close()
 n+batch.len
""", ("E130", 9, 4)
    yield "guard_owner_replaced", guard + take + " inbox=par.shared_lock(Inbox{})\n" + end, ("E130", 9, 2)
    write = """import std/par
struct State: count uint,failed bool
sample(h par.SharedLock<State>,ok bool) uses sync alloc:
 guard=h.lock()
"""
    store = " w=guard.as_mut()\n if !ok: w.failed=true\n w.count--\n"
    yield "guard_store", write + store + " guard.close()\n", None
    yield "guard_store_observer", write + " first=guard.as_mut()\n" + store + """ _=first.count
 guard.close()
""", ("E130", 9, 4)
    nested = """import std/par
import std/vec
struct Node: parent ?par.Shared<Node>
enum Job: Directory(Node),File(uint)
struct Work: rows vec.Vec<vec.Vec<Job>>,failed bool
sample(h par.SharedLock<Work>,i uint) uses sync alloc:
 g=h.lock()
"""
    for label, update in (("temporary", "g.as_mut().failed=true"), ("nested", "w.rows[i].push(Job.File(i))")):
        statement = " w=g.as_mut()\n" if label == "nested" else ""
        body = statement + f" {update}\n"
        yield label, nested + body + " g.close()\n", None
        yield label + "_observer", nested + " p=g.as_mut()\n" + body + """ _=p.failed
 g.close()
""", ("E130", 11 if statement else 10, 4)

    for kind in ("SharedLock", "Locked"):
        indexed = f"""import std/par
import std/vec
struct Work: rows vec.Vec<vec.Vec<uint>>,n uint
sample(h par.{kind}<Work>,i uint) uses sync alloc:
 g=h.lock()
 p=g.as_mut()
"""
        push = " p.rows[i].push(1)\n"
        yield kind + "_indexed", indexed + " for j..i: p.rows[j].push(j)\n g.close()\n", None
        yield kind + "_extend", indexed + """ data uint[2]
 p.rows[i].extend_slice(data[..])
 g.close()
""", None
        yield kind + "_indexed_closed", indexed + push + " g.close()\n _=p.n\n", ("E130", 9, 4)
        yield kind + "_indexed_observer", indexed + """ w=g.as_mut()
 w.rows[i].push(1)
 _=p.n
 g.close()
""", ("E130", 9, 4)

    yield "cached_slice", """import std/vec
mut visits=0
struct Part: pending vec.Vec<uint>
struct Hold: item *Part,cached []uint
Hold.close() uses state: visits+=1
Hold.get() *Part: item
struct Owner: item Part
Owner.close() uses state: visits+=1
Owner.open() Hold:
 out=Hold{item=&item}
 out.cached=item.pending.as_slice()
 out
sample() uint uses alloc state:
 owner=Owner{Part{}}
 owner.item.pending.push(1)
 guard=owner.open()
 batch=guard.get().pending.take()
 guard.close()
 batch.len
""", ("E130", 18, 2)

    yield from projected_owner_cases()

    fields = ",".join(f"n{i}" for i in range(64))
    values = ",".join(map(str, range(64)))
    yield "wide_field", prefix + f"""struct Record: {fields} uint
Record.at() View: View{{&n63}}
sample() uint uses state:
 r=Record{{{values}}}
 v=r.at()
 r.n63=3
 *v.field
""", ("E130", 11, 3)

    table = """import std/map
import std/str
struct Row: text str
sample() uint uses alloc:
 b=str.buf_from("sample")
 m=map.new_fast<uint,Row>()
 m.set(1,Row{b.as_str()})
"""
    clone = table + """ c=m.clone()
 m.close()
"""
    read = " row=c.get(1) else return 0\n row.text.len\n"
    yield "copy_after_source_close", clone + read, None
    yield "copy_keeps_nested_value", clone + ' b.push("x")\n' + " if c.get(1)==none: 0 else: 1\n", ("E130", 11, 5)
    moved = table + """ it=m.into_iter()
 m.set(2,Row{"next"})
 pair=it.next() else return 0
 it.close()
"""
    yield "pair_after_iterator_close", moved + " pair.1.text.len\n", None
    yield "pair_keeps_nested_value", moved + ' b.push("x")\n pair.1.text.len\n', ("E130", 13, 2)
    yield "cursor_still_borrows_table", table + """ it=m.iter_ref()
 m.close()
 if it.next()==none: 0 else: 1
""", ("E130", 10, 5)
    yield "copy_keeps_key", """import std/map
import std/str
sample() map.Map<str,uint> uses alloc:
 b=str.buf_from("key")
 m=map.new_fast<str,uint>()
 m.set(b.as_str(),1)
 m.clone()
""", ("E122", 3, 1)
    yield "receiver_clone_view", prefix + """struct Record: n uint
Record.clone() View: View{&n}
sample() uint uses state:
 r=Record{1}
 v=r.clone()
 r.n=2
 *v.field
""", ("E130", 11, 3)

    owned = """import std/owned_map
import std/str
struct Row: text str
sample() owned_map.OwnedStrMap<Row> uses alloc:
 b=str.buf_from("leaf")
 m=owned_map.new<Row>()
"""
    for name, entry, site in (
        ("copy_owns_key", 'b.as_str(),Row{"value"}', None),
        ("copy_retains_value", '"key",Row{b.as_str()}', ("E122", 4, 1)),
    ):
        yield name, owned + f" m.set({entry})\n copy=m.clone()\n copy\n", site

    yield "pop_through_pointer_field", """import std/str
import std/vec
struct Row: text str
struct Source: data *vec.Vec<Row>
sample() uint uses alloc:
 b=str.buf_from("leaf")
 v=vec.new<Row>()
 v.push(Row{b.as_str()})
 box=Source{&v}
 p=&box
 item=p.data.pop() else return 0
 b.push("stem")
 item.text.len
""", ("E130", 13, 2)


def main():
    compilers, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    passed = total = 0
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="owned_receiver_", dir=target) as folder:
        for name, source, site in cases():
            total += 1
            path = Path(folder) / (name + ".qq")
            path.write_text(source)
            results = [check(binary, path) for binary in compilers]
            local, other, rows = results[0]
            if name == "payload":
                encoded, = rows.elements()
                message = "use of 'item' invalidated by mutation of 'pool'" + REPAIR
                if json.loads(encoded)["msg"] != message:
                    raise AssertionError(encoded)
            expected = Counter([site] if site else [])
            if matching_results(results) and local == expected and not other:
                passed += 1
            else:
                print(f"{name} expected {expected}, observed {local}, other {other}")
    print(f"Owned receiver views passed {passed}/{total} {mode} cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
