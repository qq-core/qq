mod abi;
mod agg_eq;
mod call;
mod ctrl;
mod destruction;
mod expr;
mod extern_abi;
mod fmt;
mod fstr;
mod globals;
mod implicit;
mod loops;
mod lower;
mod lvalue;
mod opt;
mod opt_loop;
mod payload;
mod stmt;
mod trap;
mod visit;

pub use trap::Bound;
pub(crate) use trap::Symbols;

pub use extern_abi::{Callbacks, ExternRecord, ExternPtr, ExternSig};
pub use fmt::sanitize_name;
pub use lower::{lower, lower_opts, try_lower_opts};
pub(crate) use lower::try_lower_traced;
pub use opt::{eval_bin, eval_un, optimize};
pub(crate) use opt::{optimize_live, trap_cleanup};
pub use visit::{
    count_defs, for_each_def, for_each_def_mut,
    for_each_term_use, for_each_term_use_mut, for_each_use, for_each_use_mut,
};

use crate::check::FnSig;
use crate::types::{ExternId, FnId, TyId, TypeArena};
use std::collections::{BTreeMap, HashMap};

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct Local(pub u32);

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct BlockId(pub u32);

/// All scalar MIR registers are 64-bit little-endian; `f32`/`f64` travel as IEEE-754 bit patterns.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum MBinOp {
    Add,
    Sub,
    Mul,
    /// Assumes `b != 0` (lowering emits a `TRAP_DIV0` guard unless `b` is known non-zero).
    UDiv,
    SDiv,
    URem,
    SRem,
    And,
    Or,
    Xor,
    Shl,
    ShrU,
    ShrS,
    Eq,
    Ne,
    LtU,
    LeU,
    GtU,
    GeU,
    LtS,
    LeS,
    GtS,
    GeS,
    MinU,
    MaxU,
    MinS,
    MaxS,
    // IEEE-754 32-bit float (stored in low 32 bits of u64).
    FAdd32,
    FSub32,
    FMul32,
    FDiv32,
    FEq32,
    FNe32,
    FLt32,
    FLe32,
    FGt32,
    FGe32,
    // IEEE-754 64-bit float.
    FAdd64,
    FSub64,
    FMul64,
    FDiv64,
    FEq64,
    FNe64,
    FLt64,
    FLe64,
    FGt64,
    FGe64,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub enum MUnOp {
    Neg,
    BitNot,
    Sext8,
    Sext16,
    Sext32,
    Zext8,
    Zext16,
    Zext32,
    FNeg32,
    FNeg64,
    I64ToF64,
    U64ToF64,
    I64ToF32,
    U64ToF32,
    F64ToI64,
    F64ToU64,
    F32ToI64,
    F32ToU64,
    F32ToF64,
    F64ToF32,
}

/// Uniform runtime / OS intrinsic ABI implemented identically by all executable backends.
#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash, PartialOrd, Ord)]
pub enum RuntimeFn {
    Alloc,      // (size) -> ptr
    Realloc,    // (ptr, size) -> ptr
    Free,       // (ptr) -> void
    WriteFd,    // (fd, ptr, len) -> i64
    ReadFd,     // (fd, ptr, len) -> i64
    OpenFd,     // (path_ptr, path_len, flags, mode) -> i64
                // [0=ro, 1=wo|creat|trunc, 2=rw|creat, 3=wo|creat|append, 4=wo|creat|excl, 5=rw]
    CloseFd,    // (fd) -> i64
    FileSize,   // (fd) -> i64
    TruncateFd, // (fd, size) -> i64
    FileSync,   // (fd, data_only) -> i64
    SeekFd,     // (fd, offset, whence) -> i64
    PreadFd,    // (fd, dst, len, offset) -> i64
    PwriteFd,   // (fd, src, len, offset) -> i64
    Stat,       // (kind, arg0, arg1, out_words) -> i64
    FileExists, // (path_ptr, path_len) -> u64 (0/1)
    RemoveFile, // (path_ptr, path_len) -> i64
    Mkdir,      // (path_ptr, path_len) -> i64
    ChmodExec,  // (path_ptr, path_len) -> i64
    ArgsLen,    // () -> u64
    ArgPtr,     // (idx) -> ptr
    ArgLen,     // (idx) -> u64
    RunProc,    // (argv_ptrs, argv_lens, argc) -> i64 (exit code, -1 on spawn err)
    Getenv,     // (name_ptr, name_len, out_len_ptr) -> ptr (0 if unset)
    ClockNs,    // () -> u64
    UnixMs,     // () -> i64
    SignalInstall, // () -> u64 (1 if signal handling is installed)
    ResetChildSignal,
    SignalTake,    // () -> u64 (pending signal number, or 0)
    Exit,       // (code) -> void
    PrintStr,   // (ptr, len) -> void (stdout + '\n')
    EprintStr,  // (ptr, len) -> void (stderr + '\n')
    PrintU,     // (val) -> void (stdout u64 + '\n')
    PrintI, PrintF,
    // Atomics (64-bit seq_cst on aligned address; AtomicCas returns previous value).
    AtomicLoad, AtomicStore, AtomicAdd, AtomicSub, AtomicXchg, AtomicCas,
    // Threads, sleep, hardware concurrency and clocks.
    ThreadSpawn, ThreadJoin, SleepNs, CpuCount, ClockMs,
    // Opaque portable mutexes & condvars (heap-allocated handles, freed via *Free).
    MutexNew, MutexFree, MutexLock, MutexUnlock,
    CondNew, CondFree, CondWait, CondWaitTimeout, CondSignal, CondBroadcast,
    // TCP streams and UDP datagrams share polling and CloseFd.
    TcpListen, TcpLocalPort, TcpAccept, TcpConnect, Udp, FdSetNonblock, PollFds, Reactor,
    // Portable filesystem & process helpers.
    PathKind, ReadDir, FsAt, FsLockRange, Rename, RemoveDir, RealPath, GetPid,
    // Portable ISA / bit-manipulation / OS CSPRNG / raw instruction builtins.
    Crc32U8, Crc32U32, Crc32U64, Popcnt, Clz, Ctz, Bswap32, Bswap64, Umulh, SysRandom, HashSeed, AsmU32, Sha256Block,
}

impl RuntimeFn {
    pub fn returns_val(self) -> bool {
        !matches!(
            self,
            Self::Free | Self::Exit | Self::ResetChildSignal | Self::PrintStr | Self::EprintStr
                | Self::PrintU | Self::PrintI | Self::PrintF
                | Self::AtomicStore | Self::SleepNs | Self::MutexFree | Self::MutexLock
                | Self::MutexUnlock | Self::CondFree | Self::CondWait | Self::CondSignal | Self::CondBroadcast
                | Self::AsmU32 | Self::Sha256Block
        )
    }

    pub fn is_atomic(self) -> bool {
        matches!(
            self,
            Self::AtomicLoad | Self::AtomicStore | Self::AtomicAdd
                | Self::AtomicSub | Self::AtomicXchg | Self::AtomicCas
        )
    }

    pub fn is_net(self) -> bool {
        matches!(
            self,
            Self::TcpListen | Self::TcpLocalPort | Self::TcpAccept | Self::TcpConnect
                | Self::Udp | Self::FdSetNonblock | Self::PollFds | Self::Reactor
        )
    }

    pub fn uses_threads_or_net(self) -> bool {
        matches!(self, Self::ThreadSpawn | Self::ThreadJoin | Self::CondWait) || self.is_net()
    }

    pub fn arity(self) -> usize {
        match self {
            Self::ArgsLen | Self::ClockNs | Self::UnixMs | Self::SignalInstall
            | Self::SignalTake | Self::ResetChildSignal | Self::CpuCount | Self::MutexNew
            | Self::CondNew | Self::GetPid | Self::HashSeed => 0,
            Self::Alloc | Self::Free | Self::CloseFd | Self::FileSize | Self::ArgPtr | Self::ArgLen
            | Self::Exit | Self::PrintU | Self::PrintI | Self::PrintF | Self::AtomicLoad
            | Self::ThreadJoin | Self::SleepNs | Self::MutexFree | Self::MutexLock | Self::MutexUnlock
            | Self::CondFree | Self::CondSignal | Self::CondBroadcast | Self::TcpLocalPort | Self::TcpAccept
            | Self::ClockMs | Self::Popcnt | Self::Clz | Self::Ctz | Self::Bswap32 | Self::Bswap64 | Self::AsmU32 => 1,
            Self::TruncateFd | Self::FileSync | Self::Realloc | Self::FileExists | Self::RemoveFile
            | Self::Mkdir | Self::ChmodExec
            | Self::PrintStr | Self::EprintStr | Self::AtomicStore | Self::AtomicAdd | Self::AtomicSub
            | Self::AtomicXchg | Self::ThreadSpawn | Self::CondWait | Self::FdSetNonblock
            | Self::PathKind | Self::RemoveDir | Self::Crc32U8 | Self::Crc32U32 | Self::Crc32U64
            | Self::Umulh | Self::SysRandom | Self::Sha256Block => 2,
            Self::CondWaitTimeout => 3,
            Self::SeekFd | Self::WriteFd | Self::ReadFd | Self::RunProc | Self::Getenv | Self::AtomicCas
            | Self::TcpListen | Self::RealPath => 3,
            Self::Stat | Self::PreadFd | Self::PwriteFd | Self::OpenFd
            | Self::ReadDir | Self::Rename | Self::FsLockRange => 4,
            Self::TcpConnect | Self::Udp | Self::PollFds | Self::Reactor => 5,
            Self::FsAt => 6,
        }
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Hash)]
pub struct CallSig {
    /// Plain fn pointer type. Interfaces and capturing closures have a private ABI.
    pub fn_ptr: Option<crate::types::TyId>,
    pub params: u32,
    pub returns_val: bool,
    pub has_sret: bool,
    pub sret_size: u32,
}

#[derive(Debug, Clone)]
pub enum Inst {
    Const(Local, u64),
    Copy(Local, Local),
    GlobalAddr(Local, u32),
    GlobalDataAddr(Local, u32),
    StackAddr(Local, u32),
    FnAddr(Local, FnId),
    Bin {
        dst: Local,
        op: MBinOp,
        a: Local,
        b: Local,
    },
    Un {
        dst: Local,
        op: MUnOp,
        a: Local,
    },
    Load {
        dst: Local,
        addr: Local,
        bytes: u8,
        volatile: bool,
        mmio: bool,
    },
    Store {
        addr: Local,
        val: Local,
        bytes: u8,
        volatile: bool,
        mmio: bool,
    },
    MemCopy {
        dst: Local,
        src: Local,
        len: Local,
    },
    MemZero {
        dst: Local,
        len: Local,
    },
    Call {
        dst: Option<Local>,
        err: Option<Local>,
        func: FnId,
        args: Vec<Local>,
    },
    CallIndirect {
        dst: Option<Local>,
        callee: Local,
        sig: CallSig,
        args: Vec<Local>,
    },
    ExternCall {
        dst: Option<Local>,
        func: ExternId,
        args: Vec<Local>,
    },
    Runtime {
        dst: Option<Local>,
        func: RuntimeFn,
        args: Vec<Local>,
    },
    /// Debug row. Calls and failing checks also update the runtime frame.
    Site {
        frame: bool,
        file: crate::span::FileId,
        line: usize,
        bounds: Option<(Bound, [Local; 2])>,
    },
    Trap {
        code: u32,
    },
}

impl Inst {
    pub fn referenced_fn(&self) -> Option<usize> {
        match *self {
            Self::Call { func, .. } | Self::FnAddr(_, func) => Some(func.0 as usize),
            _ => None,
        }
    }
}

#[derive(Debug, Clone)]
pub enum Term {
    Jump(BlockId),
    Branch {
        cond: Local,
        then_bb: BlockId,
        else_bb: BlockId,
    },
    Return {
        val: Option<Local>,
        err: Option<Local>,
    },
    Unreachable,
}

#[derive(Debug, Clone)]
pub struct BasicBlock {
    pub id: BlockId,
    pub insts: Vec<Inst>,
    pub term: Term,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum StdProc {
    Capture,
    RunStderr,
    WinChild(WinChildOp),
    DarwinLoader(DarwinLoaderOp),
    DarwinPolicy,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum DarwinLoaderOp {
    Open,
    Lookup,
    Close,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum WinChildOp {
    Spawn,
    SpawnAux,
    Wait,
    Terminate,
    Close,
}

#[derive(Debug, Clone)]
pub struct MirFn {
    pub id: FnId,
    /// A host entry wrapper has its own MIR id and its original source signature.
    pub(crate) source: FnId,
    pub intrinsic: Option<crate::types::Intrinsic>,
    pub name: String,
    pub params: Vec<Local>,
    pub fallible: bool,
    pub returns_val: bool,
    pub has_sret: bool,
    pub std_proc: Option<StdProc>,
    pub sret_size: u32,
    pub frame_size: u32,
    pub locals: u32,
    pub blocks: Vec<BasicBlock>,
}

/// C value types at a foreign call boundary. MIR carries records by address.
#[derive(Debug, Clone, Copy)]
pub enum ExternTy {
    Void,
    Bool,
    Int { bits: u8, signed: bool },
    F32,
    F64,
    Ptr { is_const: bool, source: Option<TyId> },
    Record(usize),
    Callback(usize),
}

#[derive(Debug, Clone)]
pub struct ExternFn {
    pub id: ExternId,
    pub callbacks: Vec<usize>,
    pub link_name: String,
    pub params: Vec<ExternTy>,
    pub ret: ExternTy,
}

#[derive(Debug, Clone)]
pub struct MirProgram {
    pub(crate) symbols: Option<Symbols>,
    pub fns: Vec<MirFn>,
    pub externs: Vec<ExternFn>,
    pub extern_records: Vec<ExternRecord>,
    pub extern_ptrs: HashMap<TyId, ExternPtr>,
    pub callbacks: Callbacks,
    /// Read-only constant bytes (arrays and strings). Always non-empty (at least 1 byte).
    pub rodata: Vec<u8>,
    constants: Vec<globals::Constant>,
    /// Total byte size of writable zero-initialized module globals (16-byte aligned).
    pub globals_size: u32,
    /// Optional synthesized global initializer called once before `main` or each `test`.
    pub init_fn: Option<FnId>,
    /// Functions whose address is taken via `Inst::FnAddr` (used for WASM indirect-call table).
    pub addr_taken_fns: Vec<FnId>,
    pub err_tags: BTreeMap<u32, String>,
    pub main_fn: Option<FnId>,
    /// Final error set of the selected main, keyed into err_tags.
    pub main_errors: Vec<u32>,
    pub tests: Vec<(String, FnId)>,
}

pub const TRAP_ASSERT: u32 = 0x01;
pub const TRAP_REQ: u32 = 0x02;
pub const TRAP_ENS: u32 = 0x03;
pub const TRAP_USER: u32 = 0x04;
pub const TRAP_BOUNDS: u32 = 0x05;
pub const TRAP_INV: u32 = 0x06;
pub const TRAP_DIV0: u32 = 0x10;
pub const TRAP_UNHANDLED_ERR: u32 = 0x11;
pub const TRAP_OOM: u32 = 0x12;

pub fn fn_is_fallible(sig: &FnSig) -> bool {
    sig.fallible || !sig.errs.is_empty()
}

pub fn fn_uses_sret(types: &TypeArena, sig: &FnSig) -> bool {
    sig.ret != types.void && !types.is_scalar(sig.ret)
}

/// Compute reachability mask (indexed by `FnId.0`) from `roots` + `prog.init_fn`.
pub fn reachable_fns(prog: &MirProgram, roots: &[FnId]) -> Vec<bool> {
    let mut seen = vec![false; prog.fns.len()];
    let mut stack: Vec<usize> = Vec::new();
    for &r in roots.iter().chain(prog.init_fn.iter()) {
        let i = r.0 as usize;
        if i < seen.len() && !seen[i] {
            seen[i] = true;
            stack.push(i);
        }
    }
    while let Some(i) = stack.pop() {
        for bb in &prog.fns[i].blocks {
            for inst in &bb.insts {
                if let Some(ti) = inst.referenced_fn()
                    && ti < seen.len()
                    && !seen[ti]
                {
                    seen[ti] = true;
                    stack.push(ti);
                }
            }
        }
    }
    seen
}
