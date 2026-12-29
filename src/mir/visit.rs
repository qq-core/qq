use super::{Inst, Local, MirFn, Term};

macro_rules! def_mir_visitors {
    ($use_fn:ident, $def_fn:ident, $term_fn:ident,
     $inst_ty:ty, $term_ty:ty, $arg_ty:ty, $iter:ident $(, $deref:tt)?) => {
        pub fn $use_fn(inst: $inst_ty, mut f: impl FnMut($arg_ty)) {
            match inst {
                Inst::Copy(_, a) | Inst::Un { a, .. } | Inst::Load { addr: a, .. } => f($($deref)? a),
                Inst::Bin { a, b, .. } | Inst::Store { addr: a, val: b, .. }
                | Inst::MemZero { dst: a, len: b } => {
                    f($($deref)? a);
                    f($($deref)? b);
                }
                Inst::MemCopy { dst, src, len } => {
                    f($($deref)? dst);
                    f($($deref)? src);
                    f($($deref)? len);
                }
                Inst::Call { args, .. } | Inst::ExternCall { args, .. } | Inst::Runtime { args, .. } =>
                    for a in args.$iter() { f($($deref)? a); },
                Inst::CallIndirect { callee, args, .. } => {
                    f($($deref)? callee);
                    for a in args.$iter() { f($($deref)? a); }
                }
                Inst::Site { bounds, .. } => if let Some((_, pair)) = bounds {
                    for v in pair.$iter() { f($($deref)? v); }
                },
                Inst::Const(..) | Inst::GlobalAddr(..) | Inst::GlobalDataAddr(..)
                | Inst::StackAddr(..) | Inst::FnAddr(..) | Inst::Trap { .. } => {}
            }
        }

        pub fn $def_fn(inst: $inst_ty, mut f: impl FnMut($arg_ty)) {
            match inst {
                Inst::Const(d, _) | Inst::Copy(d, _) | Inst::GlobalAddr(d, _) | Inst::GlobalDataAddr(d, _)
                | Inst::StackAddr(d, _) | Inst::FnAddr(d, _) | Inst::Bin { dst: d, .. }
                | Inst::Un { dst: d, .. } | Inst::Load { dst: d, .. } => f($($deref)? d),
                Inst::Call { dst, err, .. } => {
                    if let Some(d) = dst { f($($deref)? d); }
                    if let Some(e) = err { f($($deref)? e); }
                }
                Inst::CallIndirect { dst, .. } | Inst::ExternCall { dst, .. } | Inst::Runtime { dst, .. } =>
                    if let Some(d) = dst { f($($deref)? d); },
                Inst::Site { .. } | Inst::Store { .. } | Inst::MemCopy { .. }
                | Inst::MemZero { .. } | Inst::Trap { .. } => {}
            }
        }

        pub fn $term_fn(term: $term_ty, mut f: impl FnMut($arg_ty)) {
            match term {
                Term::Branch { cond, .. } => f($($deref)? cond),
                Term::Return { val, err } => {
                    if let Some(v) = val { f($($deref)? v); }
                    if let Some(e) = err { f($($deref)? e); }
                }
                Term::Jump(_) | Term::Unreachable => {}
            }
        }
    };
}

def_mir_visitors!(for_each_use, for_each_def, for_each_term_use, &Inst, &Term, Local, iter, *);
def_mir_visitors!(for_each_use_mut, for_each_def_mut, for_each_term_use_mut,
    &mut Inst, &mut Term, &mut Local, iter_mut);

pub fn count_defs(f: &MirFn, defs: &mut Vec<u32>) {
    defs.clear();
    defs.resize(f.locals as usize, 0);
    for &p in &f.params { defs[p.0 as usize] += 1; }
    for bb in &f.blocks {
        for inst in &bb.insts {
            for_each_def(inst, |d| defs[d.0 as usize] += 1);
        }
    }
}
