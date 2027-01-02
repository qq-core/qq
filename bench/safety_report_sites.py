# SPDX-License-Identifier: Apache-2.0
"""Cross-check library and program reachability in source and dependency reports."""


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check_sites(report, run, dep, memory):
    # Each parenthesized chain parses independently. Both the expression and
    # the nested statements cross the walkers' recursion budget.
    expr = "(trust { first() })"
    for _ in range(3):
        expr = "(" + expr + " + 1.0" * 200 + ")"
    nested = "if true { " * 130 + "_=leaf()" + " }" * 130
    d = report('extern "c_first" first() f64\nextern "c_second" second() f64\nextern "c_unused" unused() f64\n'
               f'deep() f64: {expr}\nleaf() f64: trust {{ second() }}\ndead() f64: trust {{ unused() }}\n'
               f'main():\n _=deep()\n {nested}\n')
    require((d["unsafe_blocks"], d["reachable_trust_count"], d["reachable_extern_count"], d["root_extern"]) == (3, 2, 2, 3), d)
    sites = run("audit", "--json")["items"]
    require([site["name"] for site in sites if site["kind"] == "trust"] == ["deep", "leaf", "dead"], sites)

    d = report('extern "c_probe" probe(n uint) uint req trust {n>0} ens trust arena {ret>0}\n'
               'extern unused() uint ens trust {ret>0}\n'
               'main() uint: trust {probe(1)}\n')
    require(d["unsafe_blocks"] == 4 and d["reachable_extern_count"] == 1, d)
    require([(r["fn"], r["line"], r["trust_blocks"], r["trust_arena"]) for r in d["reachable_trust_sites"]]
            == [("main.probe", 1, 2, 1), ("main.main", 3, 1, 0)], d)

    # The first inference pass sees an unresolved return type at both casts.
    d = report("f() int: (value() as int) + int(value())\nvalue(): 7\n")
    require(d["ok"] and d["mem_casts"] == d["unchecked_operations"] == 0, d)
    d = report("""import std/par
enum Phase: Pending,Ready
recv(o *par.OneShot<uint>) ?uint uses sync panic: o.recv()
try_recv(o *par.OneShot<uint>) ?uint uses sync panic: o.try_recv()
read_phase(o *par.OneShot<Phase>) ?Phase uses sync panic: o.try_recv()
""")
    fns = {row["fn"] for row in d["reachable_trust_sites"]}
    require(d["root_uses_mem"] == 0, d)
    require({"mem.Uninit.take_live", "mem.Uninit._take_live_owned"}.isdisjoint(fns), d)
    require("par.OneShot.recv" not in fns and "par.OneShot.try_recv" not in fns, d)
    d = report("""import std/par
take(s *par.Shared<uint>) ?uint uses alloc sync: s.take_last()
close(s *par.Shared<uint>) uses alloc sync: s.close()
take_lock(s *par.SharedLock<uint>) ?uint uses alloc sync: s.take_last()
close_lock(s *par.SharedLock<uint>) uses alloc sync: s.close()
""")
    require(d["root_uses_mem"] == 0, d)
    require("mem.Uninit.take_live" not in {row["fn"] for row in d["reachable_trust_sites"]}, d)
    d = report(memory)
    require((d["unsafe_blocks"], d["trust_arena"], d["uses_mem"], d["uses_state"]) == (2, 1, 2, 2), d)
    require((d["root_unsafe_blocks"], d["root_uses_mem"], d["root_uses_state"]) == (2, 2, 2), d)
    require((d["mem_calls"], d["raw_pointer_ops"], d["mem_casts"], d["global_accesses"]) == (3, 5, 1, 2), d)
    # Packed addresses and a cast on the same expression count independently.
    d = report("""packed struct Row: pad byte, items uint[2], link *uint
Row.first() *byte uses mem: (&items[0]) as *byte
follow(r *Row) *uint: &*r.link
""")
    require((d["raw_pointer_ops"], d["mem_casts"], d["unchecked_operations"]) == (1, 1, 2), d)
    d = report("mut counter uint=0\nbump() uint uses state { counter+=1; counter }\n")
    require(d["ok"] and (d["unsafe_blocks"], d["uses_mem"], d["root_uses_mem"], d["unchecked_operations"]) == (0, 0, 0, 0), d)
    require((d["uses_state"], d["root_uses_state"], d["global_accesses"]) == (1, 1, 2), d)
    d = report("get<T>(p *T) T: trust {load(p)}\nf(p *uint,b *byte) uint: get<uint>(p)+(get<byte>(b) as uint)\n")
    require(d["unsafe_blocks"] == 1 and d["root_unsafe_blocks"] == 1 and d["root_uses_mem"] == 0 and d["mem_calls"] == 2, d)
    site, = d["reachable_trust_sites"]
    require((site["fn"], site["trust_blocks"]) == ("main.get", 1), d)
    # Library roots include uninstantiated exports and pkg entry points, never private receivers or dead tests.
    library = """extern "kept" _used() uint
extern "dead" _unused() uint
extern "public_symbol" exported() uint
_call() uint uses mem: _used()
_dead() uint uses mem: _unused()
_load<T>(p *T) T: trust {load(p)}
read<T>(p *T) T: _load(p)
pkg entry(p *uint) uint: trust {load(p)}
struct Box<T>: x T
Box<T>.fetch() uint: trust {_call()}
struct _Hidden<T>: x T
_Hidden<T>.fetch() uint: trust {_dead()}
test "private": trust {_=_unused()}
"""
    d = report(library)
    require([(s["fn"], s["trust_blocks"], s["uses_mem"]) for s in d["reachable_trust_sites"]] == [
        ("main._call", 0, True), ("main._load", 1, False), ("main.entry", 1, False), ("main.Box.fetch", 1, False)
    ], d)
    require([x["c_name"] for x in d["reachable_externs"]] == ["kept", "public_symbol"], d)
    d = report(library + "main() uint: 0\n")
    require(d["reachable_trust_count"] == d["reachable_extern_count"] == 0, d)
    # Value exports are roots even without functions. Only a test-only file falls back to tests.
    dep.write_text('extern "other" foreign() int\nmut hidden fn() int = || { trust: 10 }\n')
    values = ('import helper\nextern "local" _local() int\nmut _private fn() int = || { trust: 8 }\n'
              'test "test only": trust { _=_local() }\n')
    for entry in ('extern "hook" hook() int\n', 'mut value fn() int = || { trust: 42 }\n'):
        d = report(values + entry)
        if entry.startswith("extern"):
            require([x["symbol"] for x in d["reachable_externs"]] == ["main.hook"], d)
            require(not d["reachable_trust_sites"], d)
        else:
            site, = d["reachable_trust_sites"]
            require((site["file"], site["line"], site["trust_blocks"]) == ("main.qq", 5, 1), d)
            require(not d["reachable_externs"], d)
    d = report(values)
    require([x["symbol"] for x in d["reachable_externs"]] == ["main._local"], d)
    require([s["fn"] for s in d["reachable_trust_sites"]] == ["test only"], d)
    # One specialization can fold away a source branch. Its library declaration still has both blocks.
    d = report("read<T>(p *T) uint:\n if T.size==0: return trust {0}\n trust {load(p); 1}\nf(p *uint) uint: read(p)\n")
    site, = d["reachable_trust_sites"]
    require(site["trust_blocks"] == d["root_unsafe_blocks"] == 2, d)
    # Give a nested lambda one source site even when a specialization folds its branch away.
    for cond in ("==", ">"):
        d = report(f"calc<T>(x T) uint:\n if T.size{cond}0:\n  f Fn() uint=|| {{ trust {{2}} }}\n  return f()\n 0\ngo() uint: calc(1)\n")
        site, = d["reachable_trust_sites"]
        require(site["fn"].startswith("main.<lambda@3:") and site["trust_blocks"] == d["root_unsafe_blocks"] == 1, d)
    # Follow a named value, selective import and qualified receiver while respecting a shadowing parameter.
    dep.write_text("run() uint: trust {1}\nextra<T>(p *T) T: trust {load(p)}\n"
                   "dead() uint: trust {2}\nstruct Cell<T>: p *T\nCell<T>.fetch() T: trust {load(p)}\n")
    src = ("import helper as h\nimport helper: extra,dead\n"
           "read<T>(c *h.Cell<T>,p *T,dead fn() uint) T:\n f=h.run\n _=f()+dead()\n _=extra(p)\n c.fetch()\n"
           'test "fallback": trust {_=0}\ntest "pure": assert(true)\n')
    d = report(src)
    require([s["fn"] for s in d["reachable_trust_sites"]] == ["helper.run", "helper.extra", "helper.Cell.fetch"], d)
    d = report(src.replace("read<T>", "_read<T>"))
    site, = d["reachable_trust_sites"]
    require((site["fn"], site["uses_mem"]) == ("fallback", False), d)
    dep.unlink()
    d = report("""import std/opt
exchange(slot *?uint,val uint) uint:
 prev=opt.replace(slot,val) ?? 0
 prev+(opt.take(slot) ?? 0)
""")
    require(d["root_uses_mem"] == d["reachable_trust_count"] == 0, d)
    # Compare with the same module imported. Two stores and one pointer cast suffice for a plain enum.
    cells = "import std/cell\nenum Stage: Idle, Ready, Done\n"
    control = report(cells + "read(p const *cell.Cell<Stage>) Stage: p.get()\n")
    d = report(cells + "turn(p,q const *cell.Cell<Stage>,v Stage) Stage:\n p.swap(q)\n p.replace(v)\n")
    require(control["ok"] and d["ok"] and d["root_uses_mem"] == d["root_unsafe_blocks"] == 0, d)
    require(d["unchecked_operations"] <= control["unchecked_operations"] + 3, d)
    # Safe root code importing std/ reports 0 root TCB while preserving whole-program totals.
    for name in ("eq_ignore_ascii", "contains_ignore_ascii"):
        d = report(f'import std/str\ncompare(a,b str) bool: str.{name}(a,b)\n')
        require(d["ok"] and d["root_uses_mem"] == d["reachable_trust_count"] == d["reachable_extern_count"] == 0, d)
    d = report('import std/str\nf(s str) uint: str.parse_u64(s) !_: 0\n')
    require(d["ok"] and d["unsafe_blocks"] > 0 and d["root_unsafe_blocks"] == 0 and d["root_uses_mem"] == 0, d)
    out, err = run("safety")
    require(not err and b"root_trust=0 root_mem=0" in out and b"reachable_trust=" in out and b"reachable_extern=0" in out, (out, err))
    # Transitive reachability: pure 0-trust program importing std/json and std/math reports 0 reachable trust/extern.
    d = report('import std/math\nimport std/json\nmain() uint:\n p=json.parser(" true")\n ok=p.parse_bool() ?? false\n math.clamp_u(if ok: 7 else: 0, 1, 10)\n')
    require(d["ok"] and d["unsafe_blocks"] > 0 and d["root_unsafe_blocks"] == 0, d)
    require(d["reachable_trust_count"] == 0 and d["reachable_extern_count"] == 0, d)
    require(d["reachable_trust_sites"] == [] and d["reachable_externs"] == [], d)
    # Slot initialization and overwrite are checked even when the inner type has a destructor.
    d = report('import std/mem\nstruct H: x uint\nH.close(): x=0\nmain():\n u=mem.uninit<H>()\n u.write(H{1})\n u.write(H{2})\n')
    require(d["reachable_trust_count"] == 0, d)

    d = report("""import std/mem
enum Stage: Idle, Ready, Done
exchange(a,b Stage) Stage:
 x=a; y=b
 mem.swap(&x,&y)
 mem.replace(&y,x)
""")
    require(d["root_uses_mem"] == d["reachable_trust_count"] == 0, d)
    # A drop-free cell setter through a shared reference needs no raw memory operations.
    d = report('import std/cell\nmain():\n c=cell.new(3 as uint)\n p const *cell.Cell<uint>=&c\n p.set(c.get()+2)\n assert(c.get()==5)\n')
    require(d["reachable_trust_count"] == 0, d)
    # An internal append can keep indices across growth without borrowing a slice through reserve.
    d = report("import std/vec\ngrow(v *vec.Vec<uint>,lo,hi uint) uses alloc: v.extend_from_within(lo,hi)\n")
    sites = {r["fn"]: r["trust_blocks"] for r in d["reachable_trust_sites"]}
    require(d["root_uses_mem"] == d["root_unsafe_blocks"] == 0, d)
    require("vec.Vec._grow" in sites and not ({"vec.Vec.extend_slice", "vec.Vec.push"} & sites.keys()), sites)
    require(sites.get("vec.Vec.extend_from_within") == 1, sites)
    # Replacing a word-sized owner needs only one raw exchange, with cleanup in the caller's effect set.
    d = report("import std/vec\nstruct Ticket: id uint\nTicket.close() {}\n"
               "put(v *vec.Vec<Ticket>,i uint,x Ticket): v.set(i,x)\n")
    require(d["ok"] and d["root_uses_mem"] == d["root_unsafe_blocks"] == 0, d)
    require(sum(r["trust_blocks"] for r in d["reachable_trust_sites"]) <= 1, d["reachable_trust_sites"])
    # Transitive reachability: std/vec lists ONLY reachable trust/mem functions, excluding dead std/vec functions.
    d = report('import std/vec\nmain() uses alloc:\n use v=vec.new<uint>()\n v.push(1)\n x=v.pop()??0\n assert(v.len==0&&x==1)\n')
    require(d["ok"] and d["root_unsafe_blocks"] == 0 and d["reachable_extern_count"] == 0, d)
    v_fns = {r["fn"] for r in d["reachable_trust_sites"]}
    require(v_fns == {"_core_unsafe.storage", "vec.Vec._grow", "vec.Vec.push", "vec.Vec._take_slot",
                     "_core_unsafe.empty", "_core_unsafe.dispose"}, v_fns)
    require(all(r["is_std"] and r["file"] == "std/" + r["fn"].split(".")[0] + ".qq"
               for r in d["reachable_trust_sites"]), d["reachable_trust_sites"])
    # A safe caller can sort through a callback without inheriting `mem` effects.
    d = report('import std/vec\nsort(v *vec.Vec<uint>):\n'
               ' v.sort_by(|a,b| if *a<*b: -1 elif *a>*b: 1 else: 0)\n'
               ' v.reverse()\n v.sort_by_key(|a| *a)\n v.sort_by_key(|a| (*a&1)==0)\n'
               'sort_str(v *vec.Vec<str>): v.sort_by_key(|a| *a)\n'
               'main() uses alloc:\n v=vec.new<uint>()\n for i..128: v.push(127-i)\n sort(&v)\n'
               ' s=vec.new<str>()\n s.push("z")\n s.push("a")\n sort_str(&s)\n')
    require(d["ok"] and d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d)
    # Callback comparisons run outside the three slot permutations.
    sites = d["reachable_trust_sites"]
    require(all(r["is_std"] for r in sites), sites)
    require({(r["file"], r["fn"], r["trust_blocks"]) for r in sites} == {
        ("std/_core_unsafe.qq", "_core_unsafe.storage", 1),
        ("std/vec.qq", "vec.Vec._grow", 1),
        ("std/vec.qq", "vec.Vec.push", 1),
        ("std/_core_unsafe.qq", "_core_unsafe.empty", 1),
        ("std/_core_unsafe.qq", "_core_unsafe.dispose", 1),
        ("std/_core_unsafe.qq", "_core_unsafe.swap_at", 1),
        ("std/_core_unsafe.qq", "_core_unsafe.rotate_right", 1),
        ("std/_core_unsafe.qq", "_core_unsafe.reverse", 1),
        ("std/_sort_core.qq", "_sort_core.cmp_str", 1),
        ("std/_bit_repr.qq", "_bit_repr.r_u32_le", 0),
        ("std/_bit_repr.qq", "_bit_repr.r_u64_le", 0),
    }, sites)
    d = report("""import std/vec
enum Phase: Seed,Branch,Leaf
main(v *vec.Vec<uint>,b *vec.Vec<byte>,f *vec.Vec<f64>,p *vec.Vec<bool>,e *vec.Vec<Phase>,i uint):
 v.retain(|x|*x!=i)
 b.retain(|x|*x!=1)
 f.retain(|x|*x!=2.0)
 p.retain(|x|*x)
 e.retain(|x|*x!=.Seed)
""")
    require(not d["reachable_trust_sites"], d["reachable_trust_sites"])
    # Scalar and plain enum permutations use checked accesses.
    d = report('import std/vec\nenum Phase: Seed,Branch,Leaf\n'
               'main(v *vec.Vec<uint>,b *vec.Vec<byte>,f *vec.Vec<f64>,p *vec.Vec<bool>,e *vec.Vec<Phase>,i,j uint):\n'
               ' v.swap(i,j)\n v.reverse()\n b.swap(i,j)\n b.reverse()\n'
               ' f.swap(i,j)\n f.reverse()\n p.swap(i,j)\n p.reverse()\n e.swap(i,j)\n e.reverse()\n')
    require(not d["reachable_trust_sites"], d["reachable_trust_sites"])
    # Reserving zero-sized slots only needs the aligned address chosen by storage.
    d = report("import std/vec\nstruct Mark: pad uint[0]\n"
               "make(n uint) vec.Vec<Mark> uses alloc: vec.with_cap<Mark>(n)\n")
    require(d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d)
    sites = [(r["fn"], r["trust_blocks"]) for r in d["reachable_trust_sites"]]
    require(sites == [("_core_unsafe.storage", 1)], sites)
    # Capacity checks share one package-private OOM trap across stdlib modules.
    d = report("""import std/vec
import std/str
import std/sync
import std/map
import std/owned_map
main() uses alloc sync panic:
 _=vec.with_cap<uint>(1)
 _=str.buf_with_cap(1)
 _=sync.chan<uint>(1)
 _=map.u64_with_cap(1)
 _=map.str_with_cap(1)
 _=map.with_cap<uint,uint>(1)
 _=owned_map.with_cap<uint>(1)
""")
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    require("_core_unsafe.storage" in sites, sites)
    require(not ({"vec.oom", "vec._oom", "str._oom", "sync._oom", "map_hash.oom"} & sites), sites)
    require(d["root_uses_mem"] == 0, d)
    # Only elements with a close method need the per-element drop helper.
    vector = """import std/vec
struct Drop: n uint
Drop.close(): n=0
main() uses alloc:
 v=vec.new<Drop>()
 v.push(Drop{1})
 v.close()
"""
    owning = {r["fn"] for r in report(vector)["reachable_trust_sites"]}
    plain = {r["fn"] for r in report(vector.replace("Drop.close(): n=0", ""))["reachable_trust_sites"]}
    require({"_core_unsafe.empty", "_core_unsafe.dispose"} <= owning, owning)
    require(not ({"vec.Vec.close", "vec.Vec._elem_ptr"} & owning), owning)
    require(owning - plain == {"_core_unsafe._drop_at"}, (owning, plain))
    # A scalar key lookup only trusts the table access.
    d = report("import std/map\nhas(m *map.Map<uint,uint>) bool: m.has(7)\n")
    require(d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d)
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    require(sites == {"map.Map._find"}, sites)
    # Copying a value and borrowing it both require a matching live key.
    d = report("""import std/map
copy(m const *map.Map<uint,uint>) ?uint: m.get(7)
read(m const *map.Map<uint,uint>) ?const *uint: m.get_ref(7)
write(m *map.Map<uint,uint>) ?*uint: m.get_mut(7)
""")
    require(d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d)
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    require(sites == {"map.Map._find", "map.Map.get", "_core_unsafe.empty"}, sites)
    d = report("import std/map\ncopy(m const *map.Map<str,uint>,k str) ?uint: m.get(k)\n")
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    require("mem.Uninit.as_const_ptr" not in sites, sites)
    # Insertion only reads keys in live slots. Cloning also checks that both fields are copyable.
    d = report("""import std/map
insert(m *map.Map<uint,uint>,key,v uint) uses alloc: m.set(key,v)
add(m *map.Map<str,uint>,key str) *uint uses alloc: m.entry(key)
defaulted(m *map.Map<uint,uint>,key,v uint) *uint uses alloc: m.get_or_put(key,v)
copy(m *map.Map<str,uint>) map.Map<str,uint> uses alloc: m.clone()
""")
    require(d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d)
    sites = {r["fn"]: r["trust_blocks"] for r in d["reachable_trust_sites"]}
    require("mem.Uninit.as_const_ptr" not in sites, sites)
    require(sites.get("map.Map.get_or_put") == 2, sites)
    d = report("""import std/map
import std/cell
copy(m *map.Map<uint,cell.Cell<uint>>) map.Map<uint,cell.Cell<uint>> uses alloc: m.clone()
""", 1)
    require(d["ownership_errors"] == 1 and d["errors"][0]["code"] == "E123", d)
    # Borrowing cursors check the live bit before borrowing a key or a value.
    d = report("""import std/map_iter
copy(it *map_iter.MapIter<uint,uint>) ?(uint,uint): it.next()
read(it *map_iter.MapRefIter<uint,uint>) uint:
 p=it.next() else return 0
 p.0+*p.1
""")
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    require(sites == {"map_iter.MapIter.next", "map_iter.MapRefIter.next"}, sites)
    # Draining these pairs reads initialized slots directly, including borrowed views and empty values.
    d = report("""import std/map
import std/map_iter
import std/vec
move(it *map_iter.MapIntoIter<str,uint>) ?(str,uint): it.next()
drain(m *map.Map<uint,str>) vec.Vec<(uint,str)> uses alloc: m.into_entries()
enum Phase: Cold,Hot
struct Empty{}
phase(it *map_iter.MapIntoIter<uint,Phase>) ?(uint,Phase): it.next()
pointer(it *map_iter.MapIntoIter<uint,const *uint>) ?(uint,const *uint): it.next()
views(m *map.Map<uint,const []word>) vec.Vec<(uint,const []word)> uses alloc: m.into_entries()
empty(m *map.Map<uint,Empty>) vec.Vec<(uint,Empty)> uses alloc: m.into_entries()
""")
    require(d["root_unsafe_blocks"] == d["root_uses_mem"] == 0, d)
    sites = {r["fn"] for r in d["reachable_trust_sites"]}
    require({"map_iter.MapIntoIter.next", "map.Map.into_entries"} <= sites, sites)
    require({"mem.Uninit.take", "mem.Uninit._take_live_owned"}.isdisjoint(sites), sites)
