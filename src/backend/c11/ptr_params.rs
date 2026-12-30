use super::analyze::{LK, LoopOp};
use crate::mir::{Inst, Local, MBinOp, MirFn, MirProgram, StdProc, Term, count_defs};

/// Byte position in a C object. A zero extent proves only the address.
#[derive(Clone, Copy, Default)]
struct Position {
    offset: u32,
    len: u32,
}

impl Position {
    fn shift(self, op: MBinOp, n: u64) -> Option<Self> {
        let n = u32::try_from(n).ok()?;
        let offset = if op == MBinOp::Add { self.offset.checked_add(n)? } else { self.offset.checked_sub(n)? };
        (offset <= self.len).then_some(Self { offset, ..self })
    }
}

// Heap addresses may be used as numeric keys after free or realloc.
// Keep only addresses whose objects live throughout the call as C pointers.
fn objects(f: &MirFn, params: &[bool], defs: &[u32], constants: &[Option<u64>], positions: &mut Vec<Option<Position>>) {
    positions.clear();
    positions.resize(f.locals as usize, None);
    if params.iter().any(|&p| p) {
        for ((&p, &ptr), len) in f.params.iter().zip(params).zip(spans(f, constants)) {
            if ptr { positions[p.0 as usize] = Some(Position { offset: 0, len }); }
        }
    }
    if f.has_sret && f.sret_size != 0 && defs[f.params[0].0 as usize] == 1 {
        positions[f.params[0].0 as usize] = Some(Position { offset: 0, len: f.sret_size });
    }
    for inst in f.blocks.iter().flat_map(|b| &b.insts) {
        let (dst, pos) = match *inst {
            Inst::StackAddr(d, offset) => (d, Some(Position { offset, len: f.frame_size })),
            Inst::GlobalAddr(d, _) | Inst::GlobalDataAddr(d, _) => (d, Some(Position::default())),
            Inst::Copy(d, a) => (d, positions[a.0 as usize]),
            // Only preserve C pointer arithmetic inside the proven extent.
            // A word derived from an address can still be an arbitrary integer.
            Inst::Bin { dst, op: op @ (MBinOp::Add | MBinOp::Sub), a, b } => {
                let Some(base) = positions[a.0 as usize] else { continue };
                let Some(&Some(off)) = constants.get(b.0 as usize) else { continue };
                (dst, base.shift(op, off))
            }
            _ => continue,
        };
        if defs[dst.0 as usize] == 1 { positions[dst.0 as usize] = pos; }
    }
}

pub(super) fn constants(f: &MirFn, defs: &[u32]) -> Vec<Option<u64>> {
    let mut values = vec![None; defs.len()];
    for inst in f.blocks.iter().flat_map(|b| &b.insts) {
        if let Inst::Const(d, v) = *inst && defs[d.0 as usize] == 1 {
            values[d.0 as usize] = Some(v);
        }
    }
    values
}

// Include a parameter's fixed field offsets only if every caller supplies
// that much storage. A wider integer expression still uses word arithmetic.
fn spans(f: &MirFn, constants: &[Option<u64>]) -> Vec<u32> {
    let mut needed = vec![0; f.params.len()];
    if !needed.is_empty() {
        for inst in f.blocks.iter().flat_map(|b| &b.insts) {
            if let Inst::Bin { op: MBinOp::Add, a, b, .. } = *inst
                && let Some(off) = constants[b.0 as usize].and_then(|n| u32::try_from(n).ok())
                && let Some(i) = f.params.iter().position(|p| *p == a)
            {
                needed[i] = needed[i].max(off);
            }
        }
    }
    needed
}

/// A dereference alone does not identify a pointer parameter. The same word
/// can also carry an integer on a different path. Check every caller instead.
pub(super) fn compute_ptr_params(prog: &MirProgram, live: &[bool]) -> Vec<Vec<bool>> {
    let mut available: Vec<_> = prog.fns.iter().map(|f| vec![Some(u32::MAX); f.params.len()]).collect();
    let mut needed = vec![Vec::new(); prog.fns.len()];
    let mut called = vec![false; prog.fns.len()];
    let mut defs = Vec::new();
    let mut positions = Vec::new();
    for (fi, f) in prog.fns.iter().enumerate() {
        if !live[fi] { continue; }
        count_defs(f, &mut defs);
        for (&p, slot) in f.params.iter().zip(&mut available[fi]) {
            if defs[p.0 as usize] != 1 { *slot = None; }
        }
        let values = constants(f, &defs);
        needed[fi] = spans(f, &values);
        objects(f, &[], &defs, &values, &mut positions);
        for inst in f.blocks.iter().flat_map(|b| &b.insts) {
            if let Inst::Call { func, args, .. } = inst {
                let i = func.0 as usize;
                called[i] = true;
                for (&a, slot) in args.iter().zip(&mut available[i]) {
                    let size = positions[a.0 as usize].and_then(|p| p.len.checked_sub(p.offset));
                    *slot = (*slot).min(size);
                }
            }
        }
    }
    for fid in &prog.addr_taken_fns { called[fid.0 as usize] = false; }
    available.into_iter().enumerate().map(|(i, sizes)| {
        // Windows child wrappers call C helpers with a fixed handle ABI.
        if !called[i] || matches!(prog.fns[i].std_proc, Some(StdProc::WinChild(_))) {
            return vec![false; sizes.len()];
        }
        sizes.into_iter().zip(&needed[i]).map(|(n, &need)| n >= Some(need)).collect()
    }).collect()
}

/// MIR erases casts to integers. Only give a local a C pointer type when
/// its sole definition proves it holds an object address on every path.
pub(super) fn object_offsets(
    f: &MirFn, params: &[bool], defs: &[u32], constants: &[Option<u64>], kind: &mut [LK],
) {
    let mut positions = Vec::new();
    objects(f, params, defs, constants, &mut positions);
    for (k, pos) in kind.iter_mut().zip(&positions) {
        if pos.is_some() { *k = LK::Ptr; }
    }
    // Indirect calls always pass words, even for a hidden return buffer.
    for (&p, &ptr) in f.params.iter().zip(params) {
        kind[p.0 as usize] = if ptr { LK::Ptr } else { LK::Int };
    }
}

#[derive(Clone, Copy)]
pub(super) struct Window {
    pub index: Local,
    pub row: Option<(Local, Local)>,
    pub shift: u64,
}

// Preserve affine C indexing for counted loops. A raw word is still allowed
// to step outside the object, so keep integer arithmetic as the fallback.
pub(super) fn allocation_extents(
    f: &MirFn, defs: &[u32], constants: &[Option<u64>], uses: &mut [u32], kind: &mut [LK],
) -> Vec<Option<LoopOp>> {
    let mut windows = Vec::new();
    let mut reads = Vec::new();
    for bb in &f.blocks {
        let Term::Branch { cond, then_bb, .. } = bb.term else { continue };
        if then_bb != bb.id { continue; }
        let [body @ .., Inst::Bin { op: MBinOp::Add, dst: next, a: idx, .. },
            Inst::Copy(iv, value), Inst::Bin { op: MBinOp::LtU, dst, a, b: limit }] = &bb.insts[..]
        else { continue };
        if value != next || iv != idx || a != next || *dst != cond { continue; }
        if reads.is_empty() { reads.resize(defs.len(), 0u32); }
        for inst in body {
            if let Inst::Load { addr, .. } | Inst::Store { addr, .. } = inst {
                reads[addr.0 as usize] += 1;
            }
        }
        for (j, inst) in body.iter().enumerate() {
            let Inst::Bin { op: MBinOp::Add, dst, a: base, b: off } = *inst else { continue };
            let di = dst.0 as usize;
            if defs[di] != 1 || reads[di] == 0 || uses[di] != reads[di] { continue; }
            if !matches!(kind[base.0 as usize], LK::Ptr | LK::Int) { continue; }
            // An unscaled byte index already has the form the C optimizer
            // needs. Keep the extent test for scaled element addresses.
            let [head @ .., Inst::Bin { op: MBinOp::Shl, dst: d, a, b }] = &body[..j] else { continue };
            if *d != off || defs[off.0 as usize] != 1 || off == *iv { continue; }
            let Some(s) = constants[b.0 as usize] else { continue };
            let (index, shift) = (*a, s & 63);
            let head = match head {
                [prefix @ .., Inst::Const(l, _)] if l == b => prefix,
                _ => head,
            };
            let row = if index == *iv { None } else {
                let [.., Inst::Bin { op: MBinOp::Add, dst: d, a, b }] = head else { continue };
                if *d != index || b != iv || defs[d.0 as usize] != 1 || *a == index || *a == off { continue; }
                uses[a.0 as usize] += 1;
                uses[limit.0 as usize] += 1;
                Some((*a, *limit))
            };
            // Pin the result as well as the operands. Delaying the guard
            // past a write could test a different row from the saved offset.
            for l in [dst, *iv, base, off] { uses[l.0 as usize] += 1; }
            if windows.is_empty() { windows.resize(defs.len(), None); }
            windows[di] = Some(LoopOp::Offset(Window { row, index: *iv, shift }));
            kind[di] = LK::Ptr;
        }
    }
    windows
}
