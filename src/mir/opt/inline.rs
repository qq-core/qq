use super::{borrow_pair, is_inline_candidate, visit_inst_locals};
use crate::mir::{BasicBlock, BlockId, Inst, Local, MirFn, MirProgram, Term};
use std::collections::HashSet;

// Source positions order declarations inside one module. Sibling discovery can
// change module IDs and the order in which generic instances are requested.
#[derive(Clone, Copy, PartialEq, Eq, PartialOrd, Ord)]
pub(super) struct Site {
    module: usize,
    mono: bool,
    start: u32,
    end: u32,
}

pub(super) fn sites(prog: &MirProgram, checked: &crate::check::Checked) -> Vec<Site> {
    prog.fns.iter().map(|f| {
        if let Some(sig) = checked.fns.get(f.source.0 as usize) {
            Site { module: sig.module, mono: sig.is_mono, start: sig.span.start, end: sig.span.end }
        } else {
            // The synthesized global initializer follows the source declarations.
            Site { module: usize::MAX, mono: false, start: 0, end: 0 }
        }
    }).collect()
}

struct Original {
    body: MirFn,
    casts: Option<HashSet<usize>>,
}

// Source order within a module matches a standalone test. Across modules,
// or between instances of the same declaration, use the body at the start
// of this round. Save only eligible helpers on their first change.
struct Round<'a> {
    sites: &'a [Site],
    saved: Vec<Option<Box<Original>>>,
}

impl<'a> Round<'a> {
    fn save(&mut self, prog: &MirProgram, ci: usize) {
        if self.sites.is_empty() { return; }
        if self.saved.is_empty() { self.saved.resize_with(self.sites.len(), || None); }
        let body = prog.fns[ci].clone();
        let casts = prog.callbacks.casts.get(&Some(body.id)).cloned();
        self.saved[ci] = Some(Box::new(Original { body, casts }));
    }

    fn original(&self, ci: usize, fi: usize) -> Option<&Original> {
        let old = self.saved.get(fi)?.as_deref()?;
        let (a, b) = (self.sites[ci], self.sites[fi]);
        (a.module != b.module || a == b).then_some(old)
    }

    fn eligible(&self, fns: &[MirFn], blocked: &[bool], ci: usize, fi: usize, argc: usize) -> bool {
        ci != fi && (blocked.get(fi) == Some(&false) || self.original(ci, fi).is_some())
            && argc == fns[fi].params.len()
    }
}

fn append_callee_blocks(
    caller: &mut MirFn, callee: &MirFn, base_loc: u32, base_bb: u32, cont_bb: BlockId, dst: Option<Local>,
) {
    for cb in &callee.blocks {
        let mut insts = Vec::with_capacity(cb.insts.len() + 1);
        clone_shifted(&cb.insts, base_loc, &mut insts);
        let term = match cb.term {
            Term::Jump(t) => Term::Jump(BlockId(base_bb + t.0)),
            Term::Branch { cond, then_bb, else_bb } => Term::Branch {
                cond: Local(cond.0 + base_loc),
                then_bb: BlockId(base_bb + then_bb.0),
                else_bb: BlockId(base_bb + else_bb.0),
            },
            Term::Return { val, .. } => {
                if let (Some(d), Some(rv)) = (dst, val) { insts.push(Inst::Copy(d, Local(rv.0 + base_loc))); }
                Term::Jump(cont_bb)
            }
            Term::Unreachable => Term::Unreachable,
        };
        caller.blocks.push(BasicBlock { id: BlockId(base_bb + cb.id.0), insts, term });
    }
}

pub(super) fn run(prog: &mut MirProgram, live: Option<&[bool]>, sites: &[Site]) {
    let nfns = prog.fns.len();
    let mut blocked: Vec<bool> = prog.fns.iter().map(|f| !is_inline_candidate(f)).collect();
    for fid in prog.main_fn.into_iter().chain(prog.init_fn).chain(prog.tests.iter().map(|t| t.1)) {
        if let Some(s) = blocked.get_mut(fid.0 as usize) { *s = true; }
    }
    let mut order: Vec<_> = (0..nfns).filter(|&i| live.is_none_or(|mask| mask[i])).collect();
    if live.is_some() { order.sort_unstable_by_key(|&i| sites[i]); }
    let mut work = Vec::new();
    for _ in 0..2 {
        let mut round = Round { sites, saved: Vec::new() };
        order.retain(|&ci| {
            if prog.fns[ci].blocks.len() > 512 { return false; }
            work.clear();
            work.extend(0..prog.fns[ci].blocks.len());
            let (mut inlines, mut fn_changed) = (0usize, false);
            while let Some(bi) = work.pop() {
                if inlines >= 32 || prog.fns[ci].blocks.len() > 512 { break; }
                let insts = &prog.fns[ci].blocks[bi].insts;
                if insts.len() > 2048 || !insts.iter().any(|i| matches!(i, Inst::Call { err: None, func, args, .. }
                    if round.eligible(&prog.fns, &blocked, ci, func.0 as usize, args.len())))
                { continue; }
                if !fn_changed && !blocked[ci] { round.save(prog, ci); }
                let orig = std::mem::take(&mut prog.fns[ci].blocks[bi].insts);
                let (mut out, mut it, mut split) = (Vec::with_capacity(orig.len() + 32), orig.into_iter(), false);
                while let Some(inst) = it.next() {
                    let Inst::Call { dst, err: None, func, args } = inst else { out.push(inst); continue; };
                    let fi = func.0 as usize;
                    if inlines >= 32 || prog.fns[ci].blocks.len() > 512
                        || !round.eligible(&prog.fns, &blocked, ci, fi, args.len())
                    { out.push(Inst::Call { dst, err: None, func, args }); continue; }
                    let (caller, callee) = borrow_pair(&mut prog.fns, ci, fi);
                    let prior = round.original(ci, fi);
                    let callee = prior.map_or(callee, |old| &old.body);
                    // A raw pointer cast has no instruction. Its ABI follows the copied body.
                    let casts = &mut prog.callbacks.casts;
                    let slots = prior.map_or_else(|| casts.get(&Some(callee.id)), |old| old.casts.as_ref());
                    if let Some(slots) = slots.cloned() {
                        casts.entry(Some(caller.id)).or_default().extend(slots);
                    }
                    let base_loc = caller.locals;
                    caller.locals += callee.locals;
                    out.extend(callee.params.iter().zip(&args).map(|(&p, &a)| Inst::Copy(Local(p.0 + base_loc), a)));
                    inlines += 1; fn_changed = true;
                    if callee.blocks.len() == 1 && let Term::Return { val, .. } = callee.blocks[0].term {
                        clone_shifted(&callee.blocks[0].insts, base_loc, &mut out);
                        if let (Some(d), Some(rv)) = (dst, val) {
                            out.push(Inst::Copy(d, Local(rv.0 + base_loc)));
                        }
                        continue;
                    }
                    let base_bb = caller.blocks.len() as u32;
                    let cont_bb = BlockId(base_bb + callee.blocks.len() as u32);
                    let orig_term = std::mem::replace(&mut caller.blocks[bi].term, Term::Jump(BlockId(base_bb)));
                    caller.blocks[bi].insts = std::mem::take(&mut out);
                    append_callee_blocks(caller, callee, base_loc, base_bb, cont_bb, dst);
                    caller.blocks.push(BasicBlock { id: cont_bb, insts: it.collect(), term: orig_term });
                    work.push(cont_bb.0 as usize);
                    split = true;
                    break;
                }
                if !split { prog.fns[ci].blocks[bi].insts = out; }
            }
            if fn_changed && !blocked[ci] && !is_inline_candidate(&prog.fns[ci]) { blocked[ci] = true; }
            fn_changed
        });
        if order.is_empty() { break; }
    }
}

fn clone_shifted(insts: &[Inst], base: u32, out: &mut Vec<Inst>) {
    out.extend(insts.iter().map(|i| { let mut c = i.clone(); visit_inst_locals(&mut c, |l| l.0 += base); c }));
}
