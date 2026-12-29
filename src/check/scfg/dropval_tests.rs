use super::*;
use crate::ast::{Arena, Program};
use crate::span::DiagBag;

fn checked(source: &str) -> (Checked, SourceMap) {
    let mut sm = SourceMap::new();
    let file = sm.add("cleanup.qq", None, source.into());
    let mut diags = DiagBag::default();
    let mut arena = Arena::default();
    let tokens = crate::lexer::lex(file, source, &mut diags);
    let module = crate::parser::parse_module("cleanup".into(), file, &tokens, &mut arena, &mut diags);
    let c = crate::check::check(Program { arena, modules: vec![module] }, &sm, &mut diags);
    assert!(diags.items.iter().all(|d| d.code.starts_with("E12") || d.code.starts_with("E13")), "{}", diags.render_json(&sm));
    (c, sm)
}

#[test]
fn no_cleanup_drop_preserves_storage_and_evaluates_arguments() {
    let source = concat!(
        "struct Owner: n uint\nOwner.close(): _=n\n",
        "struct Empty: cells Owner[0]\n",
        "noop(p *uint): drop_val(p)\nempty(p *Empty): drop_val(p)\n",
        "touch(p *uint) *uint { *p+=1; p }\n",
        "effect(p *uint): drop_val(touch(p))\n",
        "finish(p *Owner): drop_val(p)\n",
        "scalar() uint { n uint=37; drop_val(&n); drop_val(&n); n }\n",
        "wrapped() uint { n uint=37; noop(&n); effect(&n); n }\n",
        "zero() { x Empty; drop_val(&x); empty(&x); _=x }\n",
        "closed() uint { x=Owner{1}; drop_val(&x); x.n }\n",
        "closed_helper() uint { x=Owner{1}; finish(&x); x.n }\n",
    );
    let (c, sm) = checked(source);
    let facts = Facts::new(&c);
    let sum = summary::build_summaries(&c, &sm, &facts);
    for (name, closes) in [("noop", false), ("empty", false), ("effect", false), ("finish", true)] {
        let sig = c.fns.iter().find(|f| f.name == name).unwrap();
        assert_eq!(sum.fns[sig.id.0 as usize].close_p & 2 != 0, closes, "{name}");
        if name == "effect" { assert_ne!(sum.fns[sig.id.0 as usize].mut_p & 2, 0); }
    }
    for (name, closed) in [("scalar", false), ("wrapped", false), ("zero", false), ("closed", true), ("closed_helper", true)] {
        let sig = c.fns.iter().find(|f| f.name == name).unwrap();
        let body = &c.fn_bodies.iter().find(|body| body.0 == sig.id).unwrap().4;
        let cfg = lower_fn(&c, &sm, &facts, sig, body);
        assert!(!cfg.failed, "{name}");
        let out = solve::solve_cfg(&c, &cfg, &sum, &facts);
        assert!(out.converged && !out.widened, "{name}");
        if closed { assert!(out.diags.iter().any(|d| d.kind == solve::DIAG_CLOSED), "{name} {:?}", out.diags); }
        else { assert!(out.diags.is_empty(), "{name} {:?}", out.diags); }
    }
}

#[test]
fn ordinary_close_calls_preserve_storage_and_argument_effects() {
    let (c, sm) = checked(concat!(
        "close(p *uint): _=p\nread(p *uint): _=p\n",
        "touch(p *uint) *uint { *p+=1; p }\nforward(p *uint): close(touch(p))\n",
        "struct Item: n uint\nItem.close(delta uint) uint { n+=delta; n }\n",
        "struct Default: n uint\nDefault.close(delta uint=2) uint { n+=delta; n }\n",
        "struct Handler: close fn(*uint)\n",
        "free() uint { x uint=7; close(&x); x }\n",
        "nested() uint { x uint=7; close(touch(&x)); x }\n",
        "method() uint { x=Item{7}; _=x.close(2); x.n }\n",
        "defaulted() uint { x=Default{7}; _=x.close(); x.n }\n",
        "aliased() uint { close=read; x uint=7; close(&x); x }\n",
        "callback() uint { h=Handler{read}; x uint=7; h.close(&x); x }\n",
    ));
    let facts = Facts::new(&c);
    let sum = summary::build_summaries(&c, &sm, &facts);
    let forward = c.fns.iter().find(|f| f.name == "forward").unwrap();
    assert_eq!(sum.fns[forward.id.0 as usize].close_p, 0);
    assert_ne!(sum.fns[forward.id.0 as usize].mut_p & 2, 0);
    for name in ["free", "nested", "method", "defaulted", "aliased", "callback"] {
        let sig = c.fns.iter().find(|f| f.name == name).unwrap();
        let body = &c.fn_bodies.iter().find(|body| body.0 == sig.id).unwrap().4;
        let cfg = lower_fn(&c, &sm, &facts, sig, body);
        assert!(!cfg.failed, "{name}");
        let out = solve::solve_cfg(&c, &cfg, &sum, &facts);
        assert!(out.converged && !out.widened, "{name}");
        assert!(out.diags.is_empty(), "{name} {:?}", out.diags);
    }
}

#[test]
fn typed_cleanup_calls_keep_implicit_and_interface_receivers() {
    let (c, sm) = checked(concat!(
        "struct Owner: n uint\nOwner.close(): _=n\nOwner.finish(): close()\n",
        "iface Closer: close()\nthrough(p Closer): p.close()\n",
        "touch(p,q *Owner) *Owner { p.close(); q }\nforward(p,q *Owner): drop_val(touch(p,q))\n",
        "closed() uint { x=Owner{7}; x.finish(); x.n }\n",
        "nested_closed() uint { x=Owner{7}; y=Owner{8}; forward(&x,&y); x.n }\n",
    ));
    let facts = Facts::new(&c);
    let sum = summary::build_summaries(&c, &sm, &facts);
    for (name, mask) in [("finish", 1), ("through", 2), ("forward", 2)] {
        let sig = c.fns.iter().find(|f| f.name == name).unwrap();
        assert_eq!(sum.fns[sig.id.0 as usize].close_p & mask, mask, "{name}");
    }
    for name in ["closed", "nested_closed"] {
        let sig = c.fns.iter().find(|f| f.name == name).unwrap();
        let body = &c.fn_bodies.iter().find(|body| body.0 == sig.id).unwrap().4;
        let cfg = lower_fn(&c, &sm, &facts, sig, body);
        let out = solve::solve_cfg(&c, &cfg, &sum, &facts);
        assert!(!cfg.failed && out.converged && !out.widened);
        assert!(out.diags.iter().any(|d| d.kind == solve::DIAG_CLOSED), "{name} {:?}", out.diags);
    }
}

#[test]
fn generic_cleanup_methods_keep_receiver_close_summaries() {
    let (c, sm) = checked(concat!(
        "struct Item: n uint\nItem.close<T>(): _=n\n",
        "closed() uint { x=Item{7}; x.close<uint>(); x.n }\n",
    ));
    let facts = Facts::new(&c);
    let sum = summary::build_summaries(&c, &sm, &facts);
    let close = c.fns.iter().find(|f| f.recv.is_some() && f.name.starts_with("close$")).unwrap();
    assert_ne!(sum.fns[close.id.0 as usize].close_p & 1, 0);
    let sig = c.fns.iter().find(|f| f.name == "closed").unwrap();
    let body = &c.fn_bodies.iter().find(|body| body.0 == sig.id).unwrap().4;
    let cfg = lower_fn(&c, &sm, &facts, sig, body);
    let out = solve::solve_cfg(&c, &cfg, &sum, &facts);
    assert!(!cfg.failed && out.converged && !out.widened);
    assert!(out.diags.iter().any(|d| d.kind == solve::DIAG_CLOSED), "{:?}", out.diags);
}

#[test]
fn forwarded_pointer_aliases_keep_possible_closes_on_the_selected_slots() {
    let padding = (0..62).map(|i| format!("n{i}")).collect::<Vec<_>>().join(",");
    let source = format!("struct Item: n uint\nItem.close(): n=0\n\
        release(p *Item): p.close()\n\
        Item.finish(other *Item) {{ self *Item=other; self.close() }}\n\
        Item.pick(other *Item,flag bool): release(if flag {{ self }} else {{ other }})\n\
        Item.relay(other *Item,flag bool): pick(other,flag)\n\
        wide({padding} uint,a,b *Item) {{ q=b; q.close() }}\n\
        wrap(p,q *Item): p.finish(q)\n\
        swap(p,q *Item): wide({}q,p)\n\
        closed(p *Item) uint {{ x=Item{{1}}; wrap(p,&x); x.n }}\n\
        live(p *Item) uint {{ x=Item{{1}}; wrap(&x,p); x.n }}\n", "0,".repeat(62));
    let (c, sm) = checked(&source);
    let facts = Facts::new(&c);
    let sum = summary::build_summaries(&c, &sm, &facts);
    assert!(sum.converged);
    let function = |name: &str| c.fns.iter().find(|f| f.name == name).unwrap();
    for (name, slots) in [
        ("finish", &[1][..]), ("wrap", &[2]), ("pick", &[0, 1]), ("relay", &[0, 1]), ("wide", &[64]), ("swap", &[1]),
    ] {
        let sig = function(name);
        let fid = sig.id.0;
        for slot in 0..=sig.params.len() {
            let expected = slots.contains(&(slot as u32));
            let edges = &sum.close_paths[fid as usize];
            assert_eq!(sum.slot_facts(sum.fns[fid as usize], slot).close_p, expected, "{name} slot {slot}");
            assert_eq!(edges.iter().any(|e| e.slot == slot as u32 && e.path == 0 && e.callback == 0), expected, "{name} {edges:?}");
            assert!(!sum.must_close(fid, slot as u32), "{name} slot {slot}");
        }
    }
    for name in ["closed", "live"] {
        let sig = function(name);
        let body = &c.fn_bodies.iter().find(|body| body.0 == sig.id).unwrap().4;
        let cfg = lower_fn(&c, &sm, &facts, sig, body);
        let out = solve::solve_cfg(&c, &cfg, &sum, &facts);
        assert!(!cfg.failed && out.converged && !out.widened);
        if name == "closed" { assert!(out.diags.iter().any(|d| d.kind == solve::DIAG_CLOSED), "{:?}", out.diags); }
        else { assert!(out.diags.is_empty(), "{:?}", out.diags); }
    }
}
