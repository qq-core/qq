use super::*;
use super::super::tests::findings;

const CURSOR: &str = concat!(
    "struct Cursor: src str,pos uint\n",
    "Cursor.next() str { t=src[pos..pos+1]; pos++; t }\n",
    "Cursor.reset(clear bool) { if clear { src=\"\" }; pos=0 }\n",
    "Cursor.bits() uint { pos++; popcnt(clear()) }\n",
    "Cursor.clear() uint { src=\"\"; 0 }\n",
);

#[test]
fn interface_retention_uses_the_evaluated_method_payload() {
    use crate::ast::{Arena, Program};
    use crate::span::{DiagBag, SourceMap};
    let source = concat!(
        "iface Work: exec(n uint) uses mem\n",
        "f(src Work, short bool) uses mem:\n w=src\n w.exec(if short: 1 else: 2)\n",
    );
    let mut sm = SourceMap::new();
    let file = sm.add("test.qq", None, source.into());
    let mut diags = DiagBag::default();
    let mut arena = Arena::default();
    let tokens = crate::lexer::lex(file, source, &mut diags);
    let module = crate::parser::parse_module("test".into(), file, &tokens, &mut arena, &mut diags);
    let c = crate::check::check(Program { arena, modules: vec![module] }, &sm, &mut diags);
    assert!(diags.items.is_empty(), "{}", diags.render_json(&sm));
    let sig = c.fns.iter().find(|f| f.name == "f").unwrap();
    let body = &c.fn_bodies.iter().find(|(fid, ..)| *fid == sig.id).unwrap().4;
    let cfg = crate::check::scfg::lower_fn(&c, &sm, &Facts::new(&c), sig, body);
    let (index, &call) = cfg.ops.iter().enumerate().find(|(_, op)| op.kind == SC_CALL).unwrap();
    let receiver = receiver(&c, call).unwrap();
    let mut st = State { current_op: index as u32 + 1, ..State::default() };
    let mut out = Vec::new();
    global_receiver(&c, &cfg, &st, call, receiver, &mut out);
    assert!(out.is_empty());
    let backing = (u64::from(SC_ROOT_LOCAL) << 56) | 12;
    let _ = add_dep(&mut st, Dep {
        place: place_key(&cfg, call.src), target: backing, address: true, ..Dep::default()
    });
    global_receiver(&c, &cfg, &st, call, receiver, &mut out);
    assert_eq!(out.len(), 1);
    assert_eq!((out[0].kind, out[0].place), (DIAG_ESCAPE, backing));
}

#[test]
fn receiver_descriptor_epochs_track_writes_without_extending_lifetimes() {
    for write in ["p.src=\"ab\"", "p=Cursor{src=\"ab\"}", "p.reset(true)", "_=p.bits()"] {
        let source = format!("{CURSOR}f() uint {{ p=Cursor{{src=\"qx\"}}; a=p.next(); {write}; a.len }}\n");
        assert!(findings(&source).iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}");
    }
    let scalar = "struct R: n uint\nR.ptr() *uint: &n\nR.set(): n=3\nf() uint { r=R{1}; p=r.ptr(); r.set(); *p }\n";
    assert!(findings(scalar).iter().any(|d| d.kind == DIAG_VIEW_MUT));
    let scalar = "struct R: n uint\nR.ptr() *uint: &n\nf() uint { r=R{1}; p=r.ptr(); r.n=3; *p }\n";
    assert!(findings(scalar).iter().any(|d| d.kind == DIAG_VIEW_MUT));
    let source = format!("{CURSOR}f(input str) str {{ p=Cursor{{src=input}}; a=p.next(); _=p.next(); p.pos=0; a }}\n");
    assert!(findings(&source).is_empty(), "{source}");
}

#[test]
fn selected_receiver_fields_preserve_backing_and_inline_storage() {
    let decl = "struct Record: spare []uint,src []uint\nRecord.view() []uint: src\n";
    let source = format!("{decl}f(input []uint) []uint {{ a=[1,2]; r=Record{{a[:] input}}; r.view() }}\n");
    assert!(findings(&source).is_empty(), "{source}");
    let source = concat!(
        "struct Cell: data byte[3]\n",
        "struct Entry: label str,cell Cell\n",
        "Entry.view() str: cell.data[:] as str\n",
        "f(input str) str { item=Entry{input Cell{}}; item.view() }\n",
    );
    assert!(findings(source).iter().any(|d| d.kind == DIAG_ESCAPE));
    for (returned, escapes) in [("ptr", false), ("&ptr", true)] {
        let ty = if escapes { "**uint" } else { "*uint" };
        let source = format!("struct Record: ptr *uint\nRecord.get() {ty}: {returned}\nf(input *uint) {ty} {{ r=Record{{input}}; r.get() }}\n");
        assert_eq!(findings(&source).iter().any(|d| d.kind == DIAG_ESCAPE), escapes, "{source}");
    }
}
#[test]
fn receiver_addresses_follow_backing_after_dereference() {
    for (decl, ret, value, param) in [
        ("struct R: src []uint", "*uint", "&src[0]", "input []uint"),
        ("struct Cell: n uint\nstruct R: src *Cell", "*uint", "&src.n", "input *Cell"),
        ("struct R: src str[1]", "str", "src[0]", "input str[1]"),
        ("struct Inner: pad uint[2],text str\nstruct R: src Inner", "str", "src.text", "input Inner"),
    ] {
        let source = format!("{decl}\nR.get() {ret}: {value}\nf({param}) {ret} {{ r=R{{input}}; r.get() }}\n");
        assert!(findings(&source).is_empty(), "{source}");
    }
    let source = "struct R: src str\nR.view() str: src\nstruct Holder: text str\nf(input str) Holder { r=R{input}; h Holder; h.text=r.view(); r.src=\"\"; h }\n";
    assert!(findings(source).iter().any(|d| d.kind == DIAG_VIEW_MUT));
}

#[test]
fn temporary_addresses_keep_owner_storage_and_scalar_reads_copy() {
    let decl = "struct Owner: data uint[2]\nOwner.close(): _=data[0]\nmake() Owner: Owner{[1,2]}\nstruct Holder: p const *uint\nkeep(h *Holder,p const *uint): h.p=p\n";
    let source = format!("{decl}f() uint {{ n=1; h=Holder{{&n}}; keep(&h,&make().data[0]); *h.p }}\n");
    assert!(findings(&source).iter().any(|d| matches!(d.kind, DIAG_ESCAPE | DIAG_VIEW_CLOSED | DIAG_VIEW_MUT)), "{source}");
    let source = format!("{decl}f() uint {{ n=make().data[0]; n }}\n");
    assert!(findings(&source).is_empty(), "{source}");
}

#[test]
fn receiver_storage_survives_explicit_dereferences_and_pointer_aliases() {
    for body in ["&n", "&self.n", "&(*self).n", "q=self; &q.n", "q=self as *R; &q.n"] {
        let source = format!("struct R: n uint\nR.ptr() *uint {{ {body} }}\nf() *uint {{ r=R{{1}}; r.ptr() }}\n");
        assert!(findings(&source).iter().any(|d| d.kind == DIAG_ESCAPE), "{source}");
    }
    let source = "struct R: n uint\nR.ptr() const *uint { p=&self; q const *R=*p; &q.n }\nf() const *uint { r=R{1}; r.ptr() }\n";
    assert!(findings(source).iter().any(|d| d.kind == DIAG_ESCAPE), "{source}");
    for body in ["data", "return data", "v []uint=data; v", "q=self; q.data", "if true { data } else { data }"] {
        let source = format!("struct R: data uint[2]\nR.view() []uint {{ {body} }}\nf() []uint {{ r=R{{[1,2]}}; r.view() }}\n");
        assert!(findings(&source).iter().any(|d| d.kind == DIAG_ESCAPE), "{source}");
    }
}

#[test]
fn receiver_value_copies_preserve_external_descriptor_backing() {
    for body in ["src", "*(&src)", "p=&src; *p"] {
        let source = format!("struct R: src str\nR.get() str {{ {body} }}\nf(input str) str {{ r=R{{input}}; r.get() }}\n");
        assert!(findings(&source).is_empty(), "{source}");
    }
    let source = "struct Inner: data uint[2],label str\nstruct R: inner Inner\nR.get() Inner: inner\nf(input str) Inner { r=R{Inner{[1,2],input}}; r.get() }\n";
    assert!(findings(source).is_empty(), "{source}");
    let source = "struct Inner: n uint\nInner.ptr() *uint: &n\nstruct R: inner Inner\nR.get() *uint: inner.ptr()\nf() *uint { r=R{Inner{1}}; r.get() }\n";
    assert!(findings(source).iter().any(|d| d.kind == DIAG_ESCAPE), "{source}");
    let source = "struct Inner: n uint\nInner.ptr() *uint: &n\nstruct R: inner *Inner\nR.get() *uint: inner.ptr()\nf(input *Inner) *uint { r=R{input}; r.get() }\n";
    assert!(findings(source).is_empty(), "{source}");
}
