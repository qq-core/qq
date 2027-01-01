//! Debug sites keep the compared operands live through MIR optimization.
use super::{Inst, Local, MBinOp, TRAP_BOUNDS, Term, lower::Lowerer};
use crate::check::Checked;
use crate::span::{FileId, SourceMap, Span};
use std::path::Path;

#[derive(Clone, Copy, Debug)]
pub enum Bound { Index, Lo, Hi }

#[derive(Clone, Debug)]
pub(crate) struct Symbols {
    pub(crate) files: Vec<String>,
    pub(crate) paths: Vec<String>,
    pub(crate) declarations: Vec<(FileId, usize)>,
    pub(crate) functions: Vec<String>,
}

impl Symbols {
    pub(super) fn new(c: &Checked, sm: &SourceMap) -> Self {
        let mut files: Vec<_> = sm.files.iter().map(|f| {
            let name = Path::new(&f.name).file_name().and_then(|s| s.to_str()).unwrap_or("<unknown>");
            name.replace(char::is_control, "?")
        }).collect();
        for m in &c.program.modules {
            if m.is_std { files[m.file.0 as usize].insert_str(0, "std/"); }
        }
        let mut functions: Vec<_> = c.fns.iter().map(|f| f.display_name(&c.types)).collect();
        functions.push("<init>".into());
        let declarations = c.fns.iter().map(|f| {
            (f.span.file, sm.get(f.span.file).line_number(f.span.start))
        }).collect();
        // Trap frames use short labels. Debuggers need the user's source path and a relocatable SDK name.
        let mut paths: Vec<_> = sm.files.iter().map(|f| {
            let path = f.path.as_deref().and_then(Path::to_str).unwrap_or(&f.name);
            if !f.in_sdk && path.starts_with("std/") { format!("./{path}") } else { path.to_owned() }
        }).collect();
        let local: std::collections::HashSet<_> = paths.iter()
            .filter_map(|p| p.strip_prefix("./").filter(|s| s.starts_with("std/")))
            .map(str::to_owned).collect();
        for m in &c.program.modules {
            if !m.is_std { continue; }
            let i = m.file.0 as usize;
            let sdk = sm.files[i].sdk_name.as_ref().unwrap_or(&files[i]);
            if !local.contains(sdk) { paths[i].clone_from(sdk); }
        }
        Self { files, paths, declarations, functions }
    }
}

impl Lowerer<'_> {
    // Nested lowering may emit rows that remain active after the enclosing span is restored.
    #[inline]
    pub(super) fn at<T>(&mut self, span: Span, lower: impl FnOnce(&mut Self) -> T) -> T {
        if self.sources.is_none() { return lower(self); }
        let saved = std::mem::replace(&mut self.span, span);
        let sites = self.debug_sites;
        let result = lower(self);
        self.span = saved;
        if self.debug_sites != sites && !self.terminated {
            self.debug_row(saved);
        }
        result
    }

    #[inline]
    pub(super) fn emit(&mut self, inst: Inst) {
        self.emit_at(inst, None);
    }

    fn emit_at(&mut self, inst: Inst, bounds: Option<(Bound, [Local; 2])>) {
        if self.terminated { return; }
        if self.sources.is_some() && matches!(inst, Inst::Trap { .. } | Inst::Call { .. }
            | Inst::CallIndirect { .. } | Inst::ExternCall { .. } | Inst::Runtime { .. }) {
            self.site(self.span, true, bounds);
        }
        self.blocks[self.cur.0 as usize].insts.push(inst);
    }

    pub(super) fn begin_statement(&mut self, span: Span) {
        self.span = span;
        self.debug_row(span);
    }

    pub(super) fn debug_row(&mut self, span: Span) {
        self.site(span, false, None);
    }

    fn site(&mut self, span: Span, frame: bool, bounds: Option<(Bound, [Local; 2])>) {
        let Some(sm) = self.sources else { return };
        self.debug_sites += 1;
        let file = span.file;
        let line = sm.get(file).line_number(span.start);
        let out = &mut self.blocks[self.cur.0 as usize].insts;
        // An empty statement has no code. Keep just the innermost location before the next instruction.
        if matches!(out.last(), Some(Inst::Site { frame: false, .. })) { out.pop(); }
        out.push(Inst::Site { file, line, frame, bounds });
    }

    pub(super) fn emit_bounds(&mut self, kind: Bound, a: Local, b: Local) {
        let op = if matches!(kind, Bound::Index) { MBinOp::GeU } else { MBinOp::GtU };
        let failed = self.bin(op, a, b);
        self.emit_check(failed, true, TRAP_BOUNDS, Some((kind, [a, b])));
    }

    pub(super) fn emit_trap_if_zero(&mut self, cond: Local, code: u32) {
        self.emit_check(cond, false, code, None);
    }

    fn emit_check(&mut self, cond: Local, on_true: bool, code: u32, bounds: Option<(Bound, [Local; 2])>) {
        let (ok, fail) = (self.new_block(), self.new_block());
        if on_true { self.branch(cond, fail, ok); } else { self.branch(cond, ok, fail); }
        self.switch_to(fail);
        self.terminate_with_trap(code, bounds);
        self.switch_to(ok);
    }

    pub(super) fn terminate_with_trap(&mut self, code: u32, bounds: Option<(Bound, [Local; 2])>) {
        self.emit_at(Inst::Trap { code }, bounds);
        self.terminate(Term::Unreachable);
    }
}
