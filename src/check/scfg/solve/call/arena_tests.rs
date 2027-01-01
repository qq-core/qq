use super::*;
use crate::ast::{Arena, Program};
use crate::span::{DiagBag, SourceMap};

fn findings(source: &str) -> Vec<Diag> {
    findings_with(source, "")
}

fn findings_with(source: &str, extra: &str) -> Vec<Diag> {
    findings_in(source, extra, "mem")
}

fn findings_in(source: &str, extra: &str, module_name: &str) -> Vec<Diag> {
    let standard = concat!("struct Arena: data byte[4],used uint\n",
        "Arena.take() str: trust arena { data[:] as str }\n",
        "Arena.reset(): used=0\nArena.rewind(n uint): used=n\n");
    let standard = format!("{standard}{extra}").replace("Arena", if module_name == "pool" { "Pool" } else { "Arena" });
    let mut sm = SourceMap::new();
    let mut diags = DiagBag::default();
    let mut arena = Arena::default();
    let mut modules = Vec::new();
    for (name, text) in [("arena_reset", source), (module_name, standard.as_str())] {
        let file = sm.add(format!("{name}.qq"), None, text.into());
        let tokens = crate::lexer::lex(file, text, &mut diags);
        let mut module = crate::parser::parse_module(name.into(), file, &tokens, &mut arena, &mut diags);
        module.is_std = name == module_name;
        module.origin = 1 + u32::from(module.is_std);
        for import in &mut module.imports { import.target = Some(1); }
        modules.push(module);
    }
    let c = crate::check::check(Program { arena, modules }, &sm, &mut diags);
    assert!(diags.items.iter().all(|d| d.code.starts_with("E12") || d.code.starts_with("E13")), "{}", diags.render_json(&sm));
    let facts = Facts::new(&c);
    let sum = super::super::super::summary::build_summaries(&c, &sm, &facts);
    let sig = c.fns.iter().find(|f| f.name == "f").unwrap();
    let body = &c.fn_bodies.iter().find(|(fid, ..)| *fid == sig.id).unwrap().4;
    let cfg = super::super::super::lower_fn(&c, &sm, &facts, sig, body);
    assert!(!cfg.failed);
    solve_cfg(&c, &cfg, &sum, &facts).diags
}

#[test]
fn projected_owner_return_drops_only_proven_sibling_loans() {
    let mut cfg = Scfg::new(0);
    let record = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_LOCAL, root: 0, ..ScfgPlace::default() });
    let owner = cfg.project(record, ScfgProjection { kind: SC_PROJ_FIELD, value: 0, origin_expr: SC_NO });
    let sibling = cfg.project(record, ScfgProjection { kind: SC_PROJ_FIELD, value: 1, origin_expr: SC_NO });
    let returned = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_TEMP, root: 0, ..ScfgPlace::default() });
    let local = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_LOCAL, root: 1, ..ScfgPlace::default() });
    let (root, sibling, returned, local) = (root_key(&cfg, record), place_key(&cfg, sibling),
        place_key(&cfg, returned), place_key(&cfg, local));
    let sibling_loan = Dep { target: local, kind: 1, address: true, ..Dep::default() };

    let mut st = State::default();
    let _ = add_dep(&mut st, Dep { place: root, ..sibling_loan });
    let _ = add_dep(&mut st, Dep { place: sibling, ..sibling_loan });
    copy_backing(&cfg, &mut st, returned, owner, 0);
    assert!(!st.deps.iter().any(|d| d.place == returned && d.target == local));

    let mut uncertain = State::default();
    let _ = add_dep(&mut uncertain, Dep { place: root, conditional: true, ..sibling_loan });
    let _ = add_dep(&mut uncertain, Dep { place: sibling, conditional: true, ..sibling_loan });
    copy_backing(&cfg, &mut uncertain, returned, owner, 0);
    assert!(uncertain.deps.iter().any(|d| d.place == returned && d.target == local));

    let mut saturated = State { saturated: true, ..State::default() };
    let _ = add_dep(&mut saturated, Dep { place: root, ..sibling_loan });
    let _ = add_dep(&mut saturated, Dep { place: sibling, ..sibling_loan });
    copy_backing(&cfg, &mut saturated, returned, owner, 0);
    assert!(saturated.deps.iter().any(|d| d.place == returned && d.target == local));
}

#[test]
fn scalar_arena_reset_invalidates_allocations_and_preserves_descriptor_addresses() {
    let declarations = "import std/mem\nstruct Row: text str\npack(s str) Row: Row{s}\n";
    for reset in ["a.reset()", "a.rewind(0)", "p.reset()", "p.rewind(0)"] {
        let source = format!("{declarations}f() uint:\n a mem.Arena\n p=&a\n v=a.take()\n r=pack(v)\n {reset}\n r.text.len\n");
        let out = findings(&source);
        let finding = out.iter().find(|d| d.kind == DIAG_VIEW_MUT).unwrap_or_else(|| panic!("{source}\n{out:?}"));
        assert_eq!((finding.primary.line, finding.primary.col, finding.origin.line, finding.origin.col,
            finding.invalidation.line, finding.invalidation.col), (10, 2, 7, 4, 9, 2), "{out:?}");
        let pointer = format!("{declarations}f() uint:\n a mem.Arena\n p=&a\n v=a.take()\n {reset}\n p.used\n");
        assert!(findings(&pointer).is_empty(), "{pointer}");
    }
    let source = format!("{declarations}f() uint {{ a mem.Arena; v=a.take(); r=pack(v); r.text.len }}\n");
    assert!(findings(&source).is_empty(), "{source}");
}

#[test]
fn implicit_self_reset_invalidates_its_arena_allocations() {
    for reset in ["reset()", "rewind(0)"] {
        let extra = format!("Arena.f() uint:\n v=take()\n {reset}\n v.len\n");
        let out = findings_with("import std/mem\n", &extra);
        let finding = out.iter().find(|d| d.kind == DIAG_VIEW_MUT).unwrap_or_else(|| panic!("{extra}\n{out:?}"));
        assert_eq!((finding.primary.line, finding.primary.col, finding.origin.line, finding.origin.col,
            finding.invalidation.line, finding.invalidation.col), (8, 2, 6, 4, 7, 2), "{out:?}");
    }
}

#[test]
fn pool_reset_and_rewind_invalidate_only_allocation_loans() {
    for reset in ["p.reset()", "p.rewind(0)"] {
        let source = format!("import std/pool\nf() uint {{ a pool.Pool; p=&a; v=a.take(); {reset}; v.len }}\n");
        assert!(findings_in(&source, "", "pool").iter().any(|d| d.kind == DIAG_VIEW_MUT), "{source}");
        let source = format!("import std/pool\nf() uint {{ a pool.Pool; p=&a; v=a.take(); {reset}; p.used }}\n");
        assert!(findings_in(&source, "", "pool").is_empty(), "{source}");
    }
}

#[test]
fn scalar_cursor_and_unrelated_reset_names_keep_external_views_live() {
    let declarations = "struct Cursor: text str,pos uint\nCursor.view() str: text\nCursor.reset(): pos=0\nCursor.rewind(n uint): pos=n\n";
    for reset in ["c.reset()", "c.rewind(0)", "p.reset()", "p.rewind(0)"] {
        let source = format!("{declarations}f(input str) str {{ c=Cursor{{input 0}}; p=&c; v=c.view(); {reset}; v }}\n");
        assert!(super::tests::findings(&source).is_empty(), "{source}");
    }
    for name in ["reset", "rewind"] {
        let source = format!("import std/mem\n{name}(): _=0\nf() uint {{ a mem.Arena; v=a.take(); {name}(); v.len }}\n");
        assert!(findings(&source).is_empty(), "{source}");
    }
}

#[test]
fn arena_reset_span_ignores_earlier_mutation_of_another_field() {
    let out = findings("import std/mem\nstruct C: arena mem.Arena,data uint[1]\n\
        f() uint:\n c C\n w=c.data[:]\n c.data[0]=1\n v=c.arena.take()\n c.arena.reset()\n v.len\n");
    let finding = out.iter().find(|d| d.primary.line == 9 && d.kind == DIAG_VIEW_MUT)
        .unwrap_or_else(|| panic!("{out:?}"));
    assert_eq!((finding.origin.line, finding.invalidation.line, finding.invalidation.col), (7, 8, 2), "{out:?}");
}

#[test]
fn sequential_resets_preserve_each_allocation_first_invalidation() {
    let out = findings("import std/mem\n\
        f() uint:\n a mem.Arena\n old=a.take()\n a.reset()\n fresh=a.take()\n a.rewind(0)\n _=old.len\n fresh.len\n");
    for (line, origin, reset) in [(8, 4, 5), (9, 6, 7)] {
        let finding = out.iter().find(|d| d.primary.line == line && d.kind == DIAG_VIEW_MUT)
            .unwrap_or_else(|| panic!("{out:?}"));
        assert_eq!((finding.origin.line, finding.invalidation.line), (origin, reset), "{out:?}");
    }
}

#[test]
fn unrelated_arenas_preserve_allocations_in_disjoint_roots_and_fields() {
    for body in [
        "a mem.Arena; b mem.Arena; v=a.take(); b.reset(); v.len",
        "c C; v=c.a.take(); c.b.reset(); v.len",
    ] {
        let source = format!("import std/mem\nstruct C: a mem.Arena,b mem.Arena\nf() uint {{ {body} }}\n");
        assert!(findings(&source).is_empty(), "{source}");
    }
}

#[test]
fn branch_join_keeps_first_reset_in_either_branch_order() {
    for arms in ["if flag { a.reset() } else {}", "if flag {} else { a.reset() }"] {
        let source = format!("import std/mem\n\
            f(flag bool) uint:\n a mem.Arena\n v=a.take()\n {arms}\n a.rewind(0)\n v.len\n");
        let out = findings(&source);
        let finding = out.iter().find(|d| d.primary.line == 7 && d.kind == DIAG_VIEW_MUT)
            .unwrap_or_else(|| panic!("{source}\n{out:?}"));
        assert_eq!((finding.origin.line, finding.invalidation.line), (4, 5), "{source}\n{out:?}");
    }
}

fn span(line: u32) -> ScfgSpan { ScfgSpan { line, col: 2, ..ScfgSpan::default() } }

#[test]
fn joined_parameter_loans_report_one_binding_for_the_same_reset() {
    let mut cfg = Scfg::new(0);
    let pid = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_PARAM, root: 1, ..ScfgPlace::default() });
    let place = place_key(&cfg, pid);
    for line in [8, 9] {
        let mut reset = op(SC_CALL);
        reset.span = span(line);
        cfg.record(reset);
    }
    let first = Dep { place, target: place + 1, generation: 1, reset_op: 1, origin: span(4), ..Dep::default() };
    let second = Dep { target: place + 2, origin: ScfgSpan { col: 9, ..span(4) }, ..first };
    let other = Dep { target: place + 3, reset_op: 2, origin: span(3), ..first };
    for deps in [vec![first, other, second], vec![second, other, first]] {
        let st = State { deps, ..State::default() };
        let mut out = Vec::new();
        check_read(&cfg, &st, pid, span(10), true, &mut out);
        assert_eq!(out.len(), 1);
        assert_eq!((out[0].kind, out[0].origin, out[0].invalidation), (DIAG_VIEW_MUT, span(4), span(8)));
    }
}

#[test]
fn direct_and_descendant_reads_share_reset_references_and_legacy_fallbacks() {
    let mut cfg = Scfg::new(0);
    let root = cfg.add_place(ScfgPlace { root_kind: SC_ROOT_LOCAL, root: 0, ..ScfgPlace::default() });
    let field = cfg.project(root, ScfgProjection { kind: SC_PROJ_FIELD, value: 0, ..ScfgProjection::default() });
    let key = place_key(&cfg, field);
    let target = root_key(&cfg, root) + 1;
    let mut reset = op(SC_CALL);
    reset.span = span(8);
    cfg.record(reset);
    for (reset_op, root_event, expected) in [(1, true, 8), (0, true, 3), (2, true, 3), (0, false, 10), (2, false, 10)] {
        let mut st = State::default();
        let dep = Dep { place: key, target, kind: 3, generation: 1, reset_op, origin: span(5), ..Dep::default() };
        let _ = add_dep(&mut st, dep);
        if root_event { let _ = add_event(&mut st.inval, root_only(target), span(3)); }
        let mut direct = Vec::new();
        check_read(&cfg, &st, field, span(10), true, &mut direct);
        let mut descendant = Vec::new();
        check_descendant_read(&cfg, &st, root_key(&cfg, root), span(10), true, &mut descendant);
        assert_eq!(direct, descendant);
        assert_eq!(direct.len(), 1);
        assert_eq!(direct[0].owner, target);
        assert_eq!((direct[0].origin.line, direct[0].invalidation.line), (5, expected));
    }
}

#[test]
fn copying_and_joining_keep_the_invalid_generation_reset_reference() {
    let root = (SC_ROOT_LOCAL as u64) << 56;
    let valid = Dep { place: root, target: root + 1, kind: 3, ..Dep::default() };
    let invalid = Dep { generation: 1, reset_op: 7, ..valid };
    for reverse in [false, true] {
        let mut st = State { reached: true, deps: vec![if reverse { invalid } else { valid }], ..State::default() };
        let other = State { reached: true, deps: vec![if reverse { valid } else { invalid }], ..State::default() };
        st.join(&other);
        assert_eq!(st.deps[0].reset_op, 7);
        st.copy_deps(root + 2, root);
        assert_eq!(st.deps.iter().find(|d| d.place == root + 2).unwrap().reset_op, 7);
    }
    for reference in [0, 7] {
        let mut dep = Dep { reset_op: reference, ..invalid };
        assert!(!join::merge_dep(&mut dep, Dep { reset_op: 9, ..invalid }));
        assert_eq!(dep.reset_op, reference);
    }
    assert_eq!(valid.reset_from(invalid), 7);
    assert_eq!(invalid.reset_from(valid), 7);
    assert_eq!(invalid.reset_from(Dep { reset_op: 9, ..invalid }), 7);
}
