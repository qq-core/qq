use super::*;
use super::super::summary::build_summaries;
use crate::ast::{Arena, Program};
use crate::span::{DiagBag, SourceMap};

fn summaries(source: &str) -> (Checked, Summary) {
    summaries_in(source, None)
}

fn summaries_in(source: &str, standard: Option<&str>) -> (Checked, Summary) {
    let mut sm = SourceMap::new();
    let file = sm.add("summary.qq", None, source.into());
    let mut diags = DiagBag::default();
    let mut arena = Arena::default();
    let tokens = crate::lexer::lex(file, source, &mut diags);
    let mut module = crate::parser::parse_module(standard.unwrap_or("summary").into(), file, &tokens, &mut arena, &mut diags);
    module.is_std = standard.is_some();
    let checked = crate::check::check(Program { arena, modules: vec![module] }, &sm, &mut diags);
    assert!(!diags.has_errors(), "{}", diags.render_json(&sm));
    let facts = super::super::Facts::new(&checked);
    let summary = build_summaries(&checked, &sm, &facts);
    (checked, summary)
}

#[test]
fn standard_vector_scalar_copies_do_not_retain_source_storage() {
    let cases = [("numbers", "uint", false), ("records", "Plain", false),
        ("arrays", "uint[2]", false), ("strings", "str", true),
        ("pointers", "*uint", true), ("views", "View", true), ("nested", "str[1]", true)];
    let mut source = concat!(
        "struct Vec<T>: ptr *T, len,cap uint\nstruct Plain: n uint\nstruct View: data []byte\n",
        "Vec<T>.copy(s const []T) uses mem: trust { memcpy(ptr as *byte,s.ptr as const *byte,s.len*T.size) }\n",
        "Vec<T>.explicit(s const []T) uses mem: trust { memcpy((self.ptr+self.len*T.size) as *byte,s.ptr as const *byte,s.len*T.size) }\n",
        "Vec<T>.copy_descriptor(s *str) uses mem: trust { memcpy(ptr as *byte,s as const *byte,str.size) }\n",
        "descriptor(v *Vec<uint>,s *str) uses mem: v.copy_descriptor(s)\n",
    ).to_string();
    for (name, ty, _) in cases {
        source.push_str(&format!("{name}(v *Vec<{ty}>,s const []{ty}) uses mem: v.copy(s)\n"));
        source.push_str(&format!("{name}_explicit(v *Vec<{ty}>,s const []{ty}) uses mem: v.explicit(s)\n"));
    }
    for standard in [None, Some("vec")] {
        let (c, sum) = summaries_in(&source, standard);
        for (name, _, views) in cases {
            for suffix in ["", "_explicit"] {
                let name = format!("{name}{suffix}");
                let id = fid(&c, &name);
                assert_eq!(sum.stores.iter().any(|edge| edge.fid == id), views || standard.is_none(), "{standard:?} {name}");
            }
        }
        assert!(sum.stores.iter().any(|edge| edge.fid == fid(&c, "descriptor")));
    }
}

fn fid(c: &Checked, name: &str) -> u32 {
    c.fns.iter().find(|f| f.name == name).unwrap().id.0
}

#[test]
fn vec_from_summarizes_its_element_input() {
    let (c, sum) = summaries_in(concat!(
        "struct Vec<T>: ptr *T, len,cap uint\n",
        "Vec<T>.close(): len=0\n",
        "from<T>(src const []T) Vec<T> uses alloc mem: Vec<T>{ptr=0 as *T len=0 cap=0}\n",
        "strings(src const []str) Vec<str> uses alloc mem: from(src)\n",
        "numbers(src const []uint) Vec<uint> uses alloc mem: from(src)\n",
    ), Some("vec"));
    let from_fns: Vec<_> = c.fns.iter().filter(|f| f.name.split('$').next() == Some("from")).collect();
    assert!(!from_fns.is_empty());
    let facts = super::super::Facts::new(&c);
    for f in from_fns {
        let crate::types::Ty::Slice { inner, .. } = *c.types.get(f.params[0].1) else { panic!("{}", f.name) };
        assert_eq!(sum.fns[f.id.0 as usize].ret_b & 2 != 0, facts.escape(inner), "{}", f.name);
    }
    assert_ne!(sum.fns[fid(&c, "strings") as usize].ret_b & 2, 0);
    assert_eq!(sum.fns[fid(&c, "numbers") as usize].ret_b & 2, 0);
}

#[test]
fn field_mutations_and_intra_struct_bindings_preserve_projection() {
    let (c, sum) = summaries(concat!(
        "struct Cell: data uint[2]\nCell.overwrite(): data=[0,0]\n",
        "struct Pair: left Cell, right Cell, view []uint\n",
        "Pair.bind(): trust { view=left.data[:] }\n",
        "Pair.explicit_bind(): trust { self.view=self.right.data[:] }\n",
        "Pair.change_left(): left.overwrite()\nPair.relay(): change_left()\n",
        "Pair.change_right(): self.right.overwrite()\nPair.close(): right.overwrite()\n",
        "struct Pool: data uint[2]\nPool.take() []uint: trust arena { data[:] }\nPool.normal() []uint: data[:]\n",
        "struct ArenaPair: pool Pool, view []uint\n",
        "ArenaPair.bind_arena(): trust { view=pool.take() }\n",
        "ArenaPair.bind_either(flag bool): trust { if flag { view=pool.take() } else { view=pool.normal() } }\n",
    ));
    for (name, fields) in [("change_left", 1), ("relay", 1), ("change_right", 2), ("close", (1 << 63) | 2)] {
        let effect = sum.fns[fid(&c, name) as usize];
        assert_eq!(effect.mut_p, 1, "{name}");
        assert_eq!(effect.mut_self_fmask, fields, "{name}");
    }
    use super::super::ir::compose_field;
    for (name, src) in [("bind", 0), ("explicit_bind", 1)] {
        let f = fid(&c, name);
        let effect = sum.fns[f as usize];
        assert_eq!((effect.mut_p, effect.scalar_mut, effect.mut_self_fmask), (0, 1, 0));
        let edges: Vec<_> = sum.intra_edges.iter().filter(|e| e.fid == f).collect();
        assert_eq!(edges.len(), 1);
        assert_eq!((edges[0].dst_fidx, edges[0].src_fidx, edges[0].kind), (2, src, 0));
        assert_eq!(edges[0].src_path, compose_field(compose_field(0, src.into()), 0));
    }
    let f = fid(&c, "bind_arena");
    let edge = sum.intra_edges.iter().find(|e| e.fid == f).unwrap();
    assert_eq!((edge.dst_fidx, edge.src_fidx, edge.kind), (1, 0, 3));
    let f = fid(&c, "bind_either");
    assert!(sum.intra_edges.iter().any(|e| e.fid == f && e.kind == 0));
}

#[test]
fn only_inline_destinations_bind_the_receiver_field() {
    let (c, sum) = summaries(concat!(
        "struct Part: text []uint\n",
        "struct Item: words uint[2], row ([]uint,uint), slots Part[2], link *Part, parts []Part\n",
        "Item.tuple(): trust { self.row.0=words[:] }\n",
        "Item.element(): trust { slots[1].text=words[:] }\n",
        "Item.pointer(): trust { link.text=words[:] }\n",
        "Item.slice(): trust { self.parts[0].text=words[:] }\n",
    ));
    for (name, dst) in [("tuple", Some(1)), ("element", Some(2)), ("pointer", None), ("slice", None)] {
        let f = fid(&c, name);
        let mut edges = sum.intra_edges.iter().filter(|e| e.fid == f);
        assert_eq!(edges.next().map(|e| (e.dst_fidx, e.src_fidx, e.kind)), dst.map(|i| (i, 0, 0)), "{name}");
        assert!(edges.next().is_none(), "{name}");
    }
}

#[test]
fn wrapped_field_sources_preserve_full_writes() {
    let (c, sum) = summaries(concat!(
        "struct Item: a uint[2], b uint[2], view ?[]uint, pair ([]uint,*uint), count ?uint\n",
        "Item.save(): trust { view=a[:] }\n",
        "Item.save_pair(): trust { self.pair=(a[:],&b[0]) }\n",
        "Item.save_count(): count=a[0]\n",
    ));
    for (name, dst, sources) in [("save", 2, 1), ("save_pair", 3, 3), ("save_count", 4, 0)] {
        let f = fid(&c, name);
        let effect = sum.fns[f as usize];
        assert_eq!((effect.mut_p, effect.scalar_mut, effect.mut_self_fmask), (1, 0, 1 << dst), "{name}");
        let mut mask = 0;
        for edge in sum.intra_edges.iter().filter(|e| e.fid == f) {
            assert_eq!((edge.dst_fidx, edge.kind), (dst, 0), "{name}");
            mask |= 1 << edge.src_fidx;
        }
        assert_eq!(mask, sources, "{name}");
    }
}

#[test]
fn receiver_sources_keep_their_borrow_kind() {
    let (c, sum) = summaries(concat!(
        "struct Pool: data uint[2]\nPool.take() []uint: trust arena { data[:] }\n",
        "Pool.pick(other []uint) ([]uint,uint): (other,1)\n",
        "struct Item: pool Pool, data uint[2], both ([]uint,[]uint), pair ([]uint,uint), link (*Item,uint)\n",
        "Item.mixed(): trust { both=(pool.take(),data[:]) }\n",
        "Item.pick_arg(): trust { pair=pool.pick(data[:]) }\n",
        "Item.all(): trust { link=(self,1) }\n",
    ));
    let edges = |name| {
        let f = fid(&c, name);
        let mut list: Vec<_> = sum.intra_edges.iter().filter(|e| e.fid == f)
            .map(|e| (e.dst_fidx, e.src_fidx, e.kind)).collect();
        list.sort_unstable();
        list
    };
    assert_eq!(edges("mixed"), [(2, 0, 3), (2, 1, 0)]);
    assert_eq!(edges("pick_arg"), [(3, 1, 0)]);
    assert_eq!(edges("all"), [(4, super::super::ir::SC_NO, 0)]);
}

#[test]
fn addressed_sibling_destination() {
    let (c, sum) = summaries(concat!(
        "struct Line: value str\n",
        "struct Record: target *Line, source str\n",
        "struct Pair: target Line, source str\n",
        "assign(out *str, item str): *out=item\n",
        "direct(r *Record): r.target.value=r.source\n",
        "forwarded(r *Record): assign(&r.target.value,r.source)\n",
        "inline_field(p *Pair): assign(&p.target.value,p.source)\n",
    ));
    let stores = |name| {
        let id = fid(&c, name);
        sum.stores.iter().filter(|e| e.fid == id)
            .map(|e| (e.dst_slot, e.src_slot, e.dst_path, e.src_path, e.borrow_src))
            .collect::<Vec<_>>()
    };
    let direct = stores("direct");
    assert_eq!(direct, [(1, 1, store::compose_path(1, 1), 2, false)]);
    assert_eq!(stores("forwarded"), direct);
    assert!(stores("inline_field").is_empty());
}

#[test]
fn retained_store_edges_propagate_receiver_and_global_destinations() {
    let (c, sum) = summaries(concat!(
        "struct Buf: out *str\n",
        "Buf.copy_buf(src *str) uses mem: memcpy(out as *byte,src as const *byte,str.size)\n",
        "struct Builder: out *str\n",
        "Builder.copy_builder(src *str) uses mem: memcpy(out as *byte,src as const *byte,str.size)\n",
        "struct Slot: text str\nmut saved=Slot{\"\"}\n",
        "write(dst *str,value str) uses mem: store(dst,value)\n",
        "capture(value str) uses mem state: write(&saved.text,value)\n",
        "direct(value str) uses state: saved.text=value\n",
        "Slot.emit(dst *str) uses mem: store(dst,text)\n",
        "forward(src *Slot,dst *str) uses mem: src.emit(dst)\n",
        "capture_receiver(src *Slot) uses mem state: src.emit(&saved.text)\n",
        "default_write(dst *str,value str,tag=0) uses mem: store(dst,value)\n",
        "capture_default(value str) uses mem state: default_write(value=value,dst=&saved.text)\n",
        "iface Writer: put(out *str,value str)\nstruct Impl: tag uint\n",
        "Impl.put(out *str,value str): *out=value\nrelay(w Writer,out *str,value str): w.put(out,value)\n",
        "bytes(dst *byte,src const *byte,n uint) uses mem: memcpy(dst,src,n)\n",
    ));
    for (name, dst_slot, src_slot) in [("copy_buf", 0, 1), ("copy_builder", 0, 1),
        ("write", 1, 2), ("emit", 1, 0), ("forward", 2, 1), ("relay", 2, 3), ("bytes", 1, 2)]
    {
        let f = fid(&c, name);
        assert!(sum.stores.iter().any(|e| (e.fid, e.dst_slot, e.src_slot) == (f, dst_slot, src_slot)), "{name}");
    }
    for name in ["capture", "direct", "capture_receiver", "capture_default"] {
        let effect = sum.fns[fid(&c, name) as usize];
        assert_eq!(effect.glob_p, 2, "{name}");
        assert_ne!(effect.glob_mut, 0, "{name}");
    }
}

#[test]
fn cached_receiver_classification_preserves_concrete_cleanup_predicate() {
    use crate::types::StructId;
    let (mut c, _) = summaries(concat!(
        "struct Plain: text str\nPlain.set(v str) { text=v; text=v }\nPlain.reset(): _=text\n",
        "struct Owner: text str\nOwner.close(): _=text\n",
        "struct Nested: owner Owner, text str\nstruct Deep: child Nested, text str\n",
        "struct EmptyOwner: cells Owner[0], text str\n",
        "struct Generic<T>: text str\nGeneric<T>.close(): _=text\n",
    ));
    let plain = c.types.structs.iter().find(|s| s.name == "Plain").unwrap().clone();
    let original = c.fns.iter().find(|f| f.name == "close" && f.recv.is_some()).unwrap().clone();
    let mut synthetic = Vec::new();
    for name in ["DeclaredGeneric", "ParameterizedClose", "NonvoidClose"] {
        let sid = StructId(c.types.structs.len() as u32);
        let mut record = plain.clone();
        record.name = name.into();
        if name == "DeclaredGeneric" { record.generic_origin = Some((0, "Generic".into(), vec![c.types.u64_])); }
        c.types.structs.push(record);
        let ty = c.types.intern(Ty::Struct(sid));
        synthetic.push((sid, ty));
        if name != "DeclaredGeneric" {
            let mut close = original.clone();
            close.id = crate::types::FnId(c.fns.len() as u32);
            close.recv = Some(sid);
            if name == "ParameterizedClose" { close.params.push(("tag".into(), c.types.u64_, false)); }
            else { close.ret = c.types.u64_; close.fallible = true; }
            c.fns.push(close);
        }
    }
    let facts = super::super::Facts::new(&c);
    assert!(facts.owns(synthetic[0].1));
    for receiver in (0..c.types.structs.len()).map(|i| Some(StructId(i as u32))).chain([None]) {
        let expected = receiver.is_some_and(|sid| {
            c.types.structs[sid.0 as usize].fields.iter().all(|f| !facts.owns(f.ty))
                && !c.fns.iter().any(|f| f.recv == Some(sid) && f.name == "close" && f.params.is_empty())
        });
        assert_eq!(receiver.is_some_and(|sid| facts.non_owning_receiver(sid)), expected, "{receiver:?}");
        if receiver == Some(synthetic[0].0) { assert!(expected); }
        if receiver == Some(synthetic[1].0) { assert!(expected); }
        if receiver == Some(synthetic[2].0) { assert!(!expected); }
    }
}

#[test]
fn failure_payload_and_guard_close_effects_follow_their_exits() {
    let (c, sum) = summaries(concat!(
        "struct Item: n uint\nItem.close(): _=n\n",
        "finish(p *Item) uint:\n p.close()\n 1\n",
        "stop(p *Item) uint!bad(uint): fail bad(finish(p))\n",
        "guarded(p *Item,ok bool) uint!bad(uint):\n ok else fail bad(finish(p))\n 0\n",
        "other(p *Item) uint!bad(uint): fail bad(p.n)\n",
        "condition(p *Item) bool:\n p.close()\n true\n",
        "checked(p *Item) uint!bad(uint):\n condition(p) else fail bad(0)\n 0\n",
        "return_binding(a,b str,ok bool) str:\n v=a\n ok else return (if true { v=b; \"\" } else { \"\" })\n v\n",
        "fail_binding(a,b str,ok bool) str!bad(uint):\n v=a\n ok else fail bad(if true { v=b; 1 } else { 2 })\n v\n",
    ));
    for (name, possible, definite) in [
        ("stop", true, true), ("guarded", true, false), ("other", false, false),
        ("checked", true, true),
    ] {
        let id = fid(&c, name);
        assert_eq!(sum.close_paths[id as usize].iter().any(|edge| edge.slot == 1 && edge.path == 0), possible, "{name}");
        assert_eq!(sum.must_close(id, 1), definite, "{name}");
    }
    for name in ["return_binding", "fail_binding"] {
        let result = sum.fns[fid(&c, name) as usize];
        assert_eq!(result.ret_b, 1 << 1, "{name}");
    }
}

#[test]
fn loop_filter_effects_reach_callers() {
    let (c, sum) = summaries(r#"
mut hits uint = 0
record_hit(n uint) bool uses state:
 hits += n
 true
iter_filter(xs []uint) uses state:
 for i,x in xs if x>i && record_hit(x): _=x
range_filter(n uint) uses state:
 for i in 0..n if i>0 && record_hit(i): _=i
relay(xs []uint) uses state: iter_filter(xs)
pure_filter(xs []uint):
 for x in xs if x>0: _=x
"#);
    for name in ["iter_filter", "range_filter", "relay"] {
        assert_eq!(sum.fns[fid(&c, name) as usize].glob_mut, 1, "{name}");
    }
    assert_eq!(sum.fns[fid(&c, "pure_filter") as usize].glob_mut, 0);
}

#[test]
fn implicit_field_mutations_follow_the_resolved_binding() {
    let (c, sum) = summaries(r#"struct Row: values uint[2]
struct Other: extra uint[2]
input(use row *Row, other *Row, branch bool):
 if branch:
  row *Row=other
  values=[1,2]
  _=row
local(use row *Row, other *Row, branch bool):
 if branch:
  row *Row=other
  with row
  values=[1,2]
ignored(use _ *Row, use _ *Other): values=[1,2]
"#);
    for (name, mask) in [("input", 2), ("local", 4), ("ignored", 2)] {
        let effect = sum.fns[fid(&c, name) as usize];
        assert_eq!(effect.mut_p, mask, "{name}");
    }
}

#[test]
fn callback_scopes_keep_distinct_bindings() {
    let (c, sum) = summaries(r#"struct Item: n uint
Item.bump(): n+=1
replace(p *Item): *p=Item{n=9}
through_scopes(a,b *Item, pick bool):
 first Fn() void=|| {}
 second Fn() void=|| {}
 if pick:
  local=a
  first=|| local.bump()
 if pick:
  local=b
  second=|| replace(local)
 first()
 second()
"#);
    let effect = sum.fns[fid(&c, "through_scopes") as usize];
    assert_eq!((effect.scalar_mut, effect.mut_p), (2, 4));
}

#[test]
fn match_summaries_track_bindings_and_definite_closes() {
    let (c, sum) = summaries(r#"struct Item: n uint
Item.close(): n=0
enum Choice: Left(first *Item, second *Item), Right(first *Item, second *Item), Empty
pick(a,b *Item) *Item: match Choice.Right(second=b, first=a) { Left(p,q) | Right(q,p): p, Empty: a }
adjacent(a,b *Item) *Item:
 local=b
 selected=Choice.Left(a,local)
 match selected { Left(q,p) | Right(p,q): p, Empty: a }
empty(a,b *Item) *Item:
 selected=Choice.Empty
 match selected { Left(p,q) | Right(q,p): p, Empty: b }
opaque(e Choice) ?*Item: match e { Left(p,_) | Right(_,p): p, Empty: none }
borrowed(e *Choice) ?*Item: match e { Left(p,_) | Right(_,p): p, Empty: none }
close_distinct(a,c *Item,b bool) uint:
 n=match b { true: { a.close(); 1 }, false: { c.close(); 0 } }
 n
close_exit(a *Item,b bool) uint:
 n=match b { true: { a.close(); 1 }, false: return 0 }
 n
close_partial(a *Item,b bool): match b { true: a.close() }
close_both(a *Item,b bool): match b { true: a.close(), false: a.close() }
close_deref(a *Item,b bool): match b { true: (*a).close(), false: a.close() }
close_loaded(a **Item,b bool): match b { true: (*a).close(), false: (*a).close() }
close_rebound(a,c *Item,b bool): match b { true: { a=c; a.close() }, false: a.close() }
close_unrelated(a *Item,b bool):
 marker=0
 marker++
 match b { true: a.close(), false: a.close() }
decision(a *Item,b bool) bool:
 a.close()
 b
close_scrutinee(a *Item,b bool): match decision(a,b) { true: {} }
"#);
    for (name, origin) in [("pick", 4), ("adjacent", 4), ("empty", 4), ("opaque", 2), ("borrowed", 2)] {
        assert_eq!(sum.fns[fid(&c, name) as usize].ret_b, origin, "{name}");
    }
    for (name, possible, definite) in [("close_distinct", 6, 0), ("close_exit", 2, 0), ("close_partial", 2, 0),
        ("close_both", 2, 2), ("close_deref", 2, 2), ("close_loaded", 2, 0),
        ("close_unrelated", 2, 2), ("close_scrutinee", 2, 2), ("close_rebound", 6, 0)] {
        let effect = sum.fns[fid(&c, name) as usize];
        assert_eq!((effect.close_p, effect.must_close), (possible, definite), "{name}");
    }
}
