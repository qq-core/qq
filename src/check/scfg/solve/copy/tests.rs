use super::*;
use crate::ast::{Arena, Program};
use crate::span::{DiagBag, SourceMap};

fn checked(source: &str) -> (Checked, SourceMap) {
    let mut sm = SourceMap::new();
    let file = sm.add("copy.qq", None, source.into());
    let mut diags = DiagBag::default();
    let mut arena = Arena::default();
    let tokens = crate::lexer::lex(file, source, &mut diags);
    let module = crate::parser::parse_module("copy".into(), file, &tokens, &mut arena, &mut diags);
    let c = crate::check::check(Program { arena, modules: vec![module] }, &sm, &mut diags);
    assert!(diags.items.iter().all(|d| d.code.starts_with("E12") || d.code.starts_with("E13")), "{}", diags.render_json(&sm));
    (c, sm)
}

fn findings(source: &str) -> Vec<Diag> {
    let (c, sm) = checked(source);
    let facts = Facts::new(&c);
    let sum = super::super::super::summary::build_summaries(&c, &sm, &facts);
    let sig = c.fns.iter().find(|f| f.name == "f").unwrap();
    let body = &c.fn_bodies.iter().find(|(fid, ..)| *fid == sig.id).unwrap().4;
    let cfg = super::super::super::lower_fn(&c, &sm, &facts, sig, body);
    assert!(!cfg.failed, "{source}");
    solve_cfg(&c, &cfg, &sum, &facts).diags
}

const DECL: &str = concat!(
    "struct Cell: data uint[2]\nstruct Row: data uint[2],label str\n",
    "identity(c *Cell) *Cell: c\n");

#[test]
fn inline_array_assignments_copy_values_without_storage_borrows() {
    for body in [
        "a=[1,2]; r=Row{label=\"v\"}; r.data=a; a[0]=0; r",
        "c=Cell{[1,2]}; r=Row{label=\"v\"}; r.data=c.data; c.data[0]=0; r",
        "a=[1,2]; p=&a; r=Row{label=\"v\"}; r.data=*p; a[0]=0; r",
        "c=Cell{[1,2]}; p=&c; r=Row{label=\"v\"}; r.data=p.data; c.data[0]=0; r",
        "cells=[Cell{[1,2]}]; r=Row{label=\"v\"}; r.data=cells[0].data; cells[0].data[0]=0; r",
        "c=Cell{[1,2]}; r=Row{label=\"v\"}; r.data=identity(&c).data; r",
    ] {
        let source = format!("{DECL}f() Row {{ {body} }}\n");
        let out = findings(&source);
        assert!(out.is_empty(), "{source}\n{out:?}");
    }
}

#[test]
fn actual_array_views_and_addresses_keep_storage_lifetimes() {
    for (ret, body) in [
        ("[]uint", "a=[1,2]; a[:]"),
        ("[]uint", "a=[1,2]; a"),
        ("[]uint", "c=Cell{[1,2]}; c.data[:]"),
        ("[]uint", "c=Cell{[1,2]}; p=&c; p.data[:]"),
        ("[]uint", "c=Cell{[1,2]}; identity(&c).data[:]"),
        ("*uint", "a=[1,2]; b=a; &b[0]"),
        ("*uint", "c=Cell{[1,2]}; &c.data[0]"),
    ] {
        let source = format!("{DECL}f() {ret} {{ {body} }}\n");
        let out = findings(&source);
        assert!(out.iter().any(|d| d.kind == DIAG_ESCAPE), "{source}\n{out:?}");
    }
    let source = format!("{DECL}f(input *Cell) []uint: identity(input).data[:]\n");
    assert!(findings(&source).is_empty());
    let source = concat!(
        "struct Owner: data uint[2]\nOwner.close(): _=data[0]\n",
        "f() uint { use o=Owner{[1,2]}; v=o.data[:]; o.close(); v[0] }\n");
    let out = findings(source);
    assert!(out.iter().any(|d| matches!(d.kind, DIAG_VIEW_CLOSED | DIAG_VIEW_MUT)), "{out:?}");
}

#[test]
fn inline_aggregates_keep_their_embedded_views() {
    let source = concat!(
        "struct Cell: view []uint\nstruct Row: cells Cell[1]\n",
        "f() Row { a=[1,2]; cells=[Cell{a[:]}]; Row{cells} }\n");
    assert!(findings(source).iter().any(|d| d.kind == DIAG_ESCAPE));
}

#[test]
fn flat_record_copies_snapshot_only_the_current_string_backing() {
    let decl = "struct R: text str\nwrite(x bytes,v str): x[0]=v[0]\n";
    for (body, aliases) in [
        ("v=s[0]; s[0].text=x as str; write(x,v.text)", false),
        ("s[0].text=x as str; v=s[0]; write(x,v.text)", true),
    ] {
        let source = format!("{decl}f(s []R,x bytes) {{ {body} }}\n");
        let out = findings(&source);
        assert_eq!(out.iter().any(|d| d.kind == DIAG_ALIAS_MUT), aliases, "{source}\n{out:?}");
        if !aliases { assert!(out.is_empty(), "{source}\n{out:?}"); }
    }
}

#[test]
fn indexed_string_getters_keep_backing_without_borrowing_the_table() {
    let decl = "copy(x []str,y str): x[0]=y\nwrite(x bytes,v str): x[0]=v[0]\nfirst(s []str) str: s[0]\n";
    for getter in ["s[0]", "first(s)"] {
        let source = format!("{decl}f(s []str): copy(s,{getter})\n");
        let out = findings(&source);
        assert!(out.is_empty(), "{source}\n{out:?}");
        let source = format!("{decl}f(s []str,x bytes) {{ s[0]=x as str; write(x,{getter}) }}\n");
        let out = findings(&source);
        assert!(out.iter().any(|d| d.kind == DIAG_ALIAS_MUT), "{source}\n{out:?}");
        let source = format!("{decl}f(s []str,x bytes) uint {{ s[0]=x as str; v={getter}; x[0]=1; v.len }}\n");
        let out = findings(&source);
        assert!(out.iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}\n{out:?}");
    }
    let source = format!("{decl}f(s []str) uint {{ p=&s[0]; s[0]=\"new\"; (*p).len }}\n");
    assert!(findings(&source).iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}");
    let source = format!("{decl}f() str {{ b byte[1]; a=[b[..] as str]; first(a[..]) }}\n");
    assert!(findings(&source).iter().any(|d| d.kind == DIAG_ESCAPE), "{source}");
}

#[test]
fn named_pointer_fields_copy_only_the_selected_backing() {
    for field in ["ptr", "selected"] {
        let decl = format!("struct R: {field} *uint,other *uint\n");
        for (init, escapes) in [("ext,&a", false), ("&a,ext", true)] {
            let source = format!("{decl}f(ext *uint) *uint {{ a=1; r=R{{{init}}}; r.{field} }}\n");
            let out = findings(&source);
            assert_eq!(out.iter().any(|d| d.kind == DIAG_ESCAPE), escapes, "{source}\n{out:?}");
        }
        for (changed, invalid) in [("a", true), ("b", false)] {
            let source = format!("{decl}f() uint {{ a=1; b=2; r=R{{&a,&b}}; v=r.{field}; {changed}=4; *v }}\n");
            let out = findings(&source);
            assert_eq!(out.iter().any(|d| d.kind == DIAG_VIEW_MUT), invalid, "{source}\n{out:?}");
        }
        let source = format!("{decl}f(ext *uint) *uint {{ a=1; b=2; r=R{{&a,&b}}; r.{field}=ext; r.{field} }}\n");
        assert!(findings(&source).is_empty(), "{source}");
    }
}

#[test]
fn scalar_method_keeps_loans_without_restarting_an_ended_receiver() {
    let (c, _) = checked("struct Gauge: n int\nGauge.sample() int: self.n\nprobe(g Gauge) int: g.sample()\n");
    let facts = Facts::new(&c);
    let origin_expr = c.expr_res.iter().find_map(|(id, res)|
        matches!(res, ExprRes::MethodCall { .. }).then_some(id.0)).unwrap();
    let mut cfg = Scfg::new(0);
    let root = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_LOCAL, ..ScfgPlace::default() });
    let field = cfg.project(root, ScfgProjection { kind: SC_PROJ_FIELD, ..ScfgProjection::default() });
    let sibling = cfg.project(root, ScfgProjection { kind: SC_PROJ_FIELD, value: 1, ..ScfgProjection::default() });
    let dst = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_TEMP, ..ScfgPlace::default() });
    let src = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_PARAM, root: 1, ..ScfgPlace::default() });
    let select = ScfgOp { origin_expr, ..op(SC_COPY).data(dst, src, field) };
    for (end, live) in [(SC_NO, true), (sibling, true), (field, false), (root, false)] {
        for closed in [false, true] {
            let mut st = State::default();
            let events = if closed { &mut st.closed } else { &mut st.moved };
            add_event(events, place_key(&cfg, end), select.span);
            transfer(&c, &cfg, &mut st, &facts, select);
            let deps = |st: &State| st.source_deps(place_key(&cfg, dst)).map(|d| d.target).collect::<Vec<_>>();
            let expected = if live { vec![place_key(&cfg, src)] } else { Vec::new() };
            assert_eq!(deps(&st), expected);
            let backing = place_key(&cfg, sibling);
            add_dep(&mut st, Dep { place: place_key(&cfg, src), target: backing, ..Dep::default() });
            transfer(&c, &cfg, &mut st, &facts, select);
            assert_eq!(deps(&st), [backing]);
        }
    }
}
