mod analyze;
mod crc32;
mod emit;
mod trap;
mod extern_abi;
mod file_pos;
mod fs_at;
mod link;
mod ptr_params;
mod rt;
mod rt_proc;
mod signal;
mod reactor;

pub(crate) use link::compile_temp;
pub use link::compile_c_to_bin;
pub(crate) use link::compile_c_to_bin_with_args;
pub(crate) use rt_proc::{is_capture_proc, std_proc_kind};
use ptr_params::compute_ptr_params;

use crate::mir::{
    ExternTy, Inst, MBinOp, MUnOp, MirProgram, RuntimeFn, StdProc, Term, reachable_fns,
};
use crate::types::{FnId, Intrinsic};
use std::collections::BTreeSet;
use std::fmt::Write;

// Stage 0 and Selfhost share the C bodies, including the runtime guards.
fn embedded_runtime(source: &str) -> &str {
    let (_, raw) = source.split_once("r\"").expect("C11 preamble");
    raw.trim_end().strip_suffix("\")").expect("C11 terminator")
}

#[derive(Default)]
pub(crate) struct Used {
    pub(crate) rt: BTreeSet<RuntimeFn>,
    floats: bool,
    f2i: bool,
    sdiv: bool,
    srem: bool,
    shrs: bool,
    mem: bool,
    vol_mem: bool,
    mmio: bool,
    fallible: bool,
    has_trap: bool,
    rodata: bool,
    globals: bool,
    has_capture: bool,
    has_win_child: bool,
    has_crc32_str: bool,
    externs: BTreeSet<u32>,
    callbacks: Vec<bool>,
}

impl Used {
    pub(crate) fn has(&self, rf: RuntimeFn) -> bool { self.rt.contains(&rf) }
    pub(crate) fn any(&self, rfs: &[RuntimeFn]) -> bool { rfs.iter().any(|rf| self.rt.contains(rf)) }
    pub(crate) fn need_args(&self) -> bool { self.any(&[RuntimeFn::ArgsLen, RuntimeFn::ArgPtr, RuntimeFn::ArgLen]) }
    pub(crate) fn need_cstr(&self) -> bool {
        use RuntimeFn::*;
        self.has_capture || self.any(&[
            OpenFd, Stat, FileExists, RemoveFile, Mkdir, ChmodExec, RunProc, Getenv,
            TcpConnect, PathKind, ReadDir, Rename, RemoveDir, RealPath,
        ])
    }
}

fn scan_used(prog: &MirProgram, live: &[bool]) -> Used {
    use MBinOp as B;
    use MUnOp as U;
    let uses_float = |params: &[ExternTy], ret: ExternTy| {
        params.iter().chain([&ret]).any(|t| matches!(t, ExternTy::F32 | ExternTy::F64))
    };
    let mut u = Used { callbacks: vec![false; prog.callbacks.sigs.len()], ..Used::default() };
    for (i, f) in prog.fns.iter().enumerate() {
        if !live[i] {
            continue;
        }
        u.fallible |= f.fallible;
        u.floats |= f.is_sqrt();
        u.has_crc32_str |= f.intrinsic == Some(Intrinsic::Crc32Ieee);
        match f.std_proc {
            Some(StdProc::Capture) => u.has_capture = true,
            Some(StdProc::RunStderr) => { u.rt.insert(RuntimeFn::RunProc); }
            Some(StdProc::WinChild(_)) => u.has_win_child = true,
            None => {}
        }
        for bb in &f.blocks {
            if matches!(bb.term, Term::Unreachable) {
                u.has_trap = true;
            }
            for inst in &bb.insts {
                match inst {
                    Inst::Runtime { func, .. } => { u.rt.insert(*func); }
                    Inst::GlobalAddr(..) => u.rodata = true,
                    Inst::GlobalDataAddr(..) => u.globals = true,
                    Inst::ExternCall { func, .. } => {
                        if u.externs.insert(func.0) {
                            let ex = &prog.externs[func.0 as usize];
                            for &n in &ex.callbacks { u.callbacks[n] = true; }
                            u.floats |= uses_float(&ex.params, ex.ret);
                        }
                    }
                    Inst::Trap { .. } => u.has_trap = true,
                    Inst::Bin { op, .. } => match op {
                        B::SDiv => u.sdiv = true,
                        B::SRem => u.srem = true,
                        B::ShrS => u.shrs = true,
                        B::FAdd32 | B::FSub32 | B::FMul32 | B::FDiv32 | B::FEq32 | B::FNe32
                        | B::FLt32 | B::FLe32 | B::FGt32 | B::FGe32 | B::FAdd64 | B::FSub64
                        | B::FMul64 | B::FDiv64 | B::FEq64 | B::FNe64 | B::FLt64 | B::FLe64
                        | B::FGt64 | B::FGe64 => u.floats = true,
                        _ => {}
                    },
                    Inst::Un { op, .. } => match op {
                        U::F64ToI64 | U::F64ToU64 | U::F32ToI64 | U::F32ToU64 => {
                            u.floats = true;
                            u.f2i = true;
                        }
                        U::Neg | U::BitNot | U::Sext8 | U::Sext16 | U::Sext32 | U::Zext8
                        | U::Zext16 | U::Zext32 => {}
                        _ => u.floats = true,
                    },
                    Inst::Load { volatile, mmio, .. } | Inst::Store { volatile, mmio, .. } => {
                        u.mem = true;
                        u.vol_mem |= *volatile;
                        u.mmio |= *mmio;
                    }
                    _ => {}
                }
            }
        }
    }
    u.floats |= u.has(RuntimeFn::PrintF) || extern_abi::active(prog, &u).any(|(_, sig)| uses_float(&sig.params, sig.ret));
    u.has_trap |= u.any(&[RuntimeFn::Alloc, RuntimeFn::Realloc, RuntimeFn::RunProc, RuntimeFn::MutexNew, RuntimeFn::CondNew, RuntimeFn::CondWaitTimeout, RuntimeFn::HashSeed]) || u.need_cstr();
    u
}

#[derive(Clone, Copy, PartialEq, Eq)]
enum Driver { Program, Test, Library }

fn emit_unit(prog: &MirProgram, live: &[bool], report_mode: bool, driver: Driver) -> (String, Used) {
    let used = scan_used(prog, live);
    let ptr_params = compute_ptr_params(prog, live);
    let mut s = String::with_capacity(live.iter().filter(|&&b| b).count() * 256 + 2048);
    if report_mode { s.push_str("#ifdef _WIN32\n#include <fcntl.h>\n#include <io.h>\n#endif\n"); }
    emit_preamble(&mut s, prog, &used, report_mode, driver);
    let symbols = prog.symbols.as_ref().filter(|_| used.has_trap && !report_mode);
    emit_body(&mut s, prog, live, &ptr_params, &used.callbacks, symbols);
    (s, used)
}

fn emit_main_start(s: &mut String, u: &Used, args: bool) {
    let proc = u.has_capture || u.has(RuntimeFn::RunProc);
    // A caught disposition resets on exec. An inherited SIG_IGN must stay ignored.
    s.push_str(if args { "int main(int argc, char **argv) {\n" } else { "int main(void) {\n" });
    s.push_str("#ifdef SIGPIPE\n");
    if proc {
        s.push_str(" struct sigaction sa = {0}, old; sa.sa_handler = qq_pipe; sigemptyset(&sa.sa_mask); sa.sa_flags = SA_RESTART;\n if (!sigaction(SIGPIPE, &sa, &old) && old.sa_handler == SIG_IGN) signal(SIGPIPE, SIG_IGN);\n");
    } else {
        s.push_str(" signal(SIGPIPE, SIG_IGN);\n");
    }
    s.push_str("#endif\n");
    if u.has(RuntimeFn::ReadFd) { s.push_str("#ifdef _WIN32\n qq_enable_binary_stdin();\n#endif\n"); }
}

pub fn emit_c(prog: &MirProgram, entry: Option<FnId>, report_mode: bool) -> String {
    let live = entry.map_or_else(|| vec![true; prog.fns.len()], |eid| reachable_fns(prog, &[eid]));
    let driver = if entry.is_some() { Driver::Program } else { Driver::Library };
    let (mut s, used) = emit_unit(prog, &live, report_mode, driver);
    if let Some(eid) = entry {
        emit_main_start(&mut s, &used, used.need_args());
        if used.need_args() { s.push_str(" qq_argc = argc; qq_argv = argv;\n"); }
        if report_mode { s.push_str(rt::REPORT_STDIO); }
        emit_entry_call(&mut s, prog, eid, report_mode, " ");
        s.push_str("}\n");
    }
    s
}

/// Emit a single C11 test-runner executable dispatching `argv[1]` (test index) for `qqc test --diff`.
pub fn emit_test_driver_c(prog: &MirProgram, entries: &[FnId]) -> String {
    let (mut s, used) = emit_unit(prog, &reachable_fns(prog, entries), true, Driver::Test);
    emit_main_start(&mut s, &used, true);
    s.push_str(" if (argc < 2) return 2;\n int idx = atoi(argv[1]);\n");
    s.push_str(rt::REPORT_STDIO);
    if used.need_args() { s.push_str(" qq_argc = argc - 2; qq_argv = argv + 2;\n"); }
    s.push_str(" switch (idx) {\n");
    for (i, &fid) in entries.iter().enumerate() {
        let _ = writeln!(s, "  case {i}: {{");
        emit_entry_call(&mut s, prog, fid, true, "   ");
        s.push_str("  }\n");
    }
    s.push_str("  default: return 3;\n }\n}\n");
    s
}

fn winsock(u: &Used) -> bool {
    use RuntimeFn::*;
    u.any(&[Udp, TcpListen, TcpLocalPort, TcpAccept, TcpConnect, FdSetNonblock])
}

fn emit_preamble(s: &mut String, prog: &MirProgram, u: &Used, report_mode: bool, driver: Driver) {
    use RuntimeFn::*;
    let child_runtime = u.has_win_child.then(rt_proc::win_child_runtime);
    let signals = driver != Driver::Library && u.has(SignalInstall);
    let need_pthread = u.any(&[
        ThreadSpawn, ThreadJoin, MutexNew, MutexFree, MutexLock, MutexUnlock,
        CondNew, CondFree, CondWait, CondWaitTimeout, CondSignal, CondBroadcast,
    ]);
    let need_unistd = u.any(&[
        ReadDir, FsAt, WriteFd, ReadFd, TruncateFd, FileSync, SeekFd, PreadFd, PwriteFd, Stat, FileExists,
        RemoveFile, RemoveDir, ChmodExec, GetPid, CpuCount, TcpListen, TcpAccept, TcpConnect,
    ]);
    let posix = [
        // Keep the runtime headers in the first KiB for both link paths.
        (u.any(&[SysRandom, HashSeed]), "#ifdef _WIN32\n#include <windows.h>\n#include <bcrypt.h>\n#endif\n"),
        (need_pthread, "#include <pthread.h>\n"),
        (!need_pthread && driver != Driver::Library && u.has(PollFds), "#ifndef _WIN32\n#include <pthread.h>\n#endif\n"),
        (u.any(&[OpenFd, ReadDir, FsAt, ChmodExec, FdSetNonblock, TcpListen, TcpAccept, TcpConnect]), "#include <fcntl.h>\n"),
        (need_unistd, "#include <unistd.h>\n"),
        (!need_unistd && u.has(CloseFd), "#ifndef QQ_WINSOCK\n#include <unistd.h>\n#endif\n"),
        ((driver != Driver::Library && u.has(WriteFd)) || u.any(&[FsAt, Mkdir, ChmodExec, PathKind, FileSize, Stat]), "#include <sys/stat.h>\n"),
        (u.any(&[PreadFd, PwriteFd]), "#include <limits.h>\n"),
        (u.any(&[FileSync, TruncateFd]), "#ifdef _WIN32\n#include <io.h>\n#endif\n"),
        (u.has(FsAt), "#ifdef _WIN32\n#include <io.h>\n#include <windows.h>\n#endif\n"),
        (u.has(ReadDir), "#include <dirent.h>\n"),
        (u.any(&[Rename, RealPath, FsLockRange]), ""),
        (u.has_capture || u.any(&[FsAt, ReadDir, Mkdir, ChmodExec, WriteFd, ReadFd, TruncateFd, FileSync, PreadFd, PwriteFd, TcpAccept, TcpConnect, PollFds, RunProc, SleepNs, CondWaitTimeout]), "#include <errno.h>\n"),
        (u.any(&[ClockNs, UnixMs, ClockMs, SleepNs, TcpConnect, PollFds, Reactor, CondNew, CondWaitTimeout]),
            "#include <time.h>\n"),
        (u.any(&[TcpListen, TcpLocalPort, TcpAccept, TcpConnect]),
            "#ifndef _WIN32\n#include <sys/socket.h>\n#include <netinet/in.h>\n#include <netinet/tcp.h>\n#include <arpa/inet.h>\n#endif\n"),
        (u.has(TcpConnect), "#ifndef _WIN32\n#include <netdb.h>\n#endif\n"),
        (u.any(&[TcpConnect, PollFds]), "#ifndef _WIN32\n#include <poll.h>\n#endif\n"),
        (u.has(WriteFd) && !u.any(&[TcpListen, TcpLocalPort, TcpAccept, TcpConnect]), "#if !defined(__APPLE__) && !defined(_WIN32)\n#include <sys/socket.h>\n#endif\n"),
        (u.any(&[SysRandom, HashSeed]), "#if defined(__APPLE__)\n#include <sys/random.h>\n#elif !defined(_WIN32)\n#include <unistd.h>\n#endif\n"),
        (signals, "#include <signal.h>\n#include <stdatomic.h>\n"),
        (u.has_win_child, child_runtime.unwrap_or_default()),
    ];
    let need_posix = u.has(Udp) || posix.iter().any(|&(c, _)| c);
    if need_posix || u.has_crc32_str || u.has(Sha256Block) {
        s.push_str("#if !defined(__FreeBSD__) && !defined(__NetBSD__) && !defined(__OpenBSD__)\n#ifdef __APPLE__\n#define _DARWIN_C_SOURCE\n#else\n");
        // Keep BSD signal semantics without requesting the extra GNU declarations.
        s.push_str(if need_posix { "#define _GNU_SOURCE\n" } else { "#ifndef _BSD_SOURCE\n#define _BSD_SOURCE\n#endif\n" });
        s.push_str("#define _XOPEN_SOURCE 700\n#define _DEFAULT_SOURCE\n#endif\n#define _POSIX_C_SOURCE 200809L\n#endif\n");
    }
    if need_posix {
        if u.has(Reactor) {
            s.push_str("#if defined(__NetBSD__) && !defined(_NETBSD_SOURCE)\n#define _NETBSD_SOURCE 1\n#endif\n");
        }
        s.push_str("#include <stdint.h>\n#include <string.h>\n#include <stdio.h>\n#include <stdlib.h>\n");
        if winsock(u) {
            s.push_str(embedded_runtime(include_str!("../../../selfhost/src/cgen_winsock_header.qq")));
        }
        for (cond, hdr) in posix {
            if cond { s.push_str(hdr); }
        }
    } else {
        // Header-free fast preamble under GCC/Clang avoids parsing ~2,000 stdlib header lines.
        let need_stdio = u.has_trap || u.has(PrintStr) || u.has(EprintStr) || report_mode || u.fallible;
        let need_cstr = u.need_cstr();
        s.push_str("#if defined(__GNUC__) || defined(__clang__)\n");
        if need_stdio { s.push_str("#include <stdio.h>\n"); }
        s.push_str(
            "typedef __UINT8_TYPE__ uint8_t; typedef __UINT16_TYPE__ uint16_t;\n\
             typedef __UINT32_TYPE__ uint32_t; typedef __UINT64_TYPE__ uint64_t;\n\
             typedef __INT8_TYPE__ int8_t; typedef __INT16_TYPE__ int16_t;\n\
             typedef __INT32_TYPE__ int32_t; typedef __INT64_TYPE__ int64_t;\n\
             typedef __SIZE_TYPE__ size_t; typedef __UINTPTR_TYPE__ uintptr_t;\n\
             #define memcpy __builtin_memcpy\n#define memmove __builtin_memmove\n#define memset __builtin_memset\n",
        );
        let decls = [
            (u.sdiv || u.srem || u.f2i || need_cstr, "#define INT64_MAX __INT64_MAX__\n#define INT64_MIN ((int64_t)-__INT64_MAX__-1)\n#define UINT64_MAX ((uint64_t)~0ULL)\n"),
            (u.has(Alloc) || need_cstr, "extern void *malloc(size_t);\n"),
            (u.has(Realloc), "extern void *realloc(void *, size_t);\n"),
            (u.has(Free) || need_cstr, "extern void free(void *);\n"),
            (u.has(Getenv), "extern char *getenv(const char *);\n"),
            (u.has(ArgLen) || u.has(Getenv), "#define strlen __builtin_strlen\n"),
            (u.has_trap || u.has(Exit), "extern _Noreturn void exit(int);\n"),
            (driver == Driver::Test, "extern int atoi(const char *);\n"),
            (!need_stdio && u.any(&[PrintU, PrintI, PrintF]), "extern int printf(const char *, ...);\n"),
        ];
        for (cond, d) in decls {
            if cond { s.push_str(d); }
        }
        s.push_str("#else\n#include <stdint.h>\n#include <string.h>\n#include <stdio.h>\n#include <stdlib.h>\n#endif\n");
    }

    if u.has(Sha256Block) {
        s.push_str("#if defined(__ARM_FEATURE_SHA2)\n#include <arm_neon.h>\n#elif defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) && !defined(QQ_SHA256_SCALAR)\n#if !defined(_WIN32)\n#define QQ_X64_SHANI 1\n#elif defined(__has_include)\n#if __has_include(<malloc.h>)\n#define QQ_X64_SHANI 1\n#endif\n#endif\n#endif\n");
    }
    if u.has_crc32_str {
        s.push_str("#if defined(__x86_64__) && (defined(__GNUC__) || defined(__clang__)) && !defined(_MSC_VER) && !defined(QQ_CRC32_SCALAR)\n#if !defined(_WIN32)\n#define QQ_X64_PCLMUL 1\n#elif defined(__has_include)\n#if __has_include(<malloc.h>)\n#define QQ_X64_PCLMUL 1\n#endif\n#endif\n#endif\n");
    }
    if u.has_capture || u.has(RunProc) {
        // Split builds share the preamble. Only the first unit contains main.
        s.push_str("#include <signal.h>\n#ifdef SIGPIPE\nstatic inline void qq_pipe(int sig) { (void)sig; }\n#endif\n");
    } else if u.has_trap || u.fallible || report_mode || u.any(&[WriteFd, PrintStr, EprintStr, PrintU, PrintI, PrintF]) {
        s.push_str("#if (__STDC_HOSTED__ || defined(_POSIX_VERSION)) && !defined(_WIN32)\n#include <signal.h>\n#endif\n");
    }
    s.push_str("#if defined(__GNUC__) || defined(__clang__)\n#define QQ_COLD __attribute__((cold))\n#define QQ_MALLOC __attribute__((malloc))\n#define QQ_UNLIKELY(x) __builtin_expect(!!(x), 0)\n");
    if u.mem {
        s.push_str("typedef uint16_t qq_u16 __attribute__((aligned(1),may_alias)); typedef uint32_t qq_u32 __attribute__((aligned(1),may_alias)); typedef uint64_t qq_u64 __attribute__((aligned(1),may_alias));\n");
        if u.floats {
            s.push_str("typedef float qq_f32t __attribute__((aligned(1),may_alias)); typedef double qq_f64t __attribute__((aligned(1),may_alias));\n");
        }
    }
    s.push_str("#else\n#define QQ_COLD\n#define QQ_MALLOC\n#define QQ_UNLIKELY(x) (x)\n");
    if u.mem {
        s.push_str("typedef uint16_t qq_u16; typedef uint32_t qq_u32; typedef uint64_t qq_u64;\n");
        if u.floats {
            s.push_str("typedef float qq_f32t; typedef double qq_f64t;\n");
        }
    }
    s.push_str("#endif\nstatic inline uint8_t *qq_ptr_add(uint8_t *p, uint64_t o) { return p ? p + (int64_t)o : (uint8_t*)(uintptr_t)o; }\nstatic inline uint8_t *qq_ptr_sub(uint8_t *p, uint64_t o) { return p ? p - (int64_t)o : (uint8_t*)(uintptr_t)(0ULL - o); }\n");

    let trap_code = if report_mode {
        "QQ_COLD static _Noreturn void qq_trap(uint32_t c) { fflush(stdout); fprintf(stderr, \"\\x1eQQ_TRAP %u\\n\", c); exit(128 + (int)(c & 63)); }\n"
    } else if prog.symbols.is_some() {
        trap::RUNTIME
    } else {
        "QQ_COLD static _Noreturn void qq_trap(uint32_t c) { fflush(stdout); fprintf(stderr, \"qq trap 0x%x\\n\", c); exit(1); }\n"
    };
    let core = [
        (u.fallible, "typedef struct { uint64_t v; uint32_t e; } qq_res;\n"),
        (u.vol_mem, "#define QQ_VMEM(T, S) static inline uint64_t qq_vld##S(const void *p) { uintptr_t a=(uintptr_t)p; if (a % _Alignof(T) == 0) return *(const volatile T*)p; T x; memcpy(&x, p, sizeof(T)); return (uint64_t)x; } static inline void qq_vst##S(void *p, uint64_t val) { T x=(T)val; uintptr_t a=(uintptr_t)p; if (a % _Alignof(T) == 0) *(volatile T*)p=x; else memcpy(p, &x, sizeof(T)); }\nQQ_VMEM(uint8_t, 1) QQ_VMEM(uint16_t, 2) QQ_VMEM(uint32_t, 4) QQ_VMEM(uint64_t, 8)\n"),
        (u.mmio, embedded_runtime(include_str!("../../../selfhost/src/cgen_mmio_rt.qq"))),
        (u.has_trap, trap_code),
        (u.sdiv, "static inline uint64_t qq_sdiv(uint64_t a, uint64_t b) { int64_t sa=(int64_t)a, sb=(int64_t)b; return (sa==INT64_MIN && sb==-1) ? (uint64_t)INT64_MIN : (uint64_t)(sa / sb); }\n"),
        (u.srem, "static inline uint64_t qq_srem(uint64_t a, uint64_t b) { int64_t sa=(int64_t)a, sb=(int64_t)b; return (sa==INT64_MIN && sb==-1) ? 0ULL : (uint64_t)(sa % sb); }\n"),
        (u.shrs, "static inline uint64_t qq_shrs(uint64_t a, uint64_t b) { uint32_t k=(uint32_t)(b & 63); int64_t sa=(int64_t)a; return (uint64_t)(sa >= 0 ? (sa >> k) : ~((~sa) >> k)); }\n"),
        (u.floats, "static inline float qq_as_f32(uint64_t u) { uint32_t x=(uint32_t)u; float f; memcpy(&f, &x, 4); return f; }\nstatic inline uint64_t qq_u32f(float f) { uint32_t x; memcpy(&x, &f, 4); return (uint64_t)x; }\nstatic inline double qq_as_f64(uint64_t u) { double d; memcpy(&d, &u, 8); return d; }\nstatic inline uint64_t qq_u64f(double d) { uint64_t x; memcpy(&x, &d, 8); return x; }\n"),
        (u.f2i, "static inline uint64_t qq_as_f64_i64(double d) { if (d != d) return 0; if (d >= 0x1p63) return (uint64_t)INT64_MAX; if (d <= -0x1p63) return (uint64_t)INT64_MIN; return (uint64_t)(int64_t)d; }\nstatic inline uint64_t qq_as_f64_u64(double d) { if (d != d || d <= 0.0) return 0; if (d >= 0x1p64) return UINT64_MAX; return (uint64_t)d; }\n"),
    ];
    for (cond, code) in core {
        if cond { s.push_str(code); }
    }
    if u.has(RuntimeFn::FsLockRange) {
        s.push_str(embedded_runtime(include_str!("../../../selfhost/src/cgen_fs_lock_range.qq")));
    }
    rt::emit_rt_helpers(s, u, report_mode, driver == Driver::Library);

    if u.rodata {
        emit_rodata(s, &prog.rodata);
    }
    if prog.globals_size > 0 && u.globals {
        let _ = writeln!(s, "static _Alignas(16) uint8_t qq_globals[{}];", prog.globals_size);
    }
    if driver != Driver::Library && u.has(ReadFd) {
        s.push_str(embedded_runtime(include_str!("../../../selfhost/src/cgen_stdin.qq")));
    }
    extern_abi::emit(s, prog, u);
}

fn emit_body(s: &mut String, prog: &MirProgram, live: &[bool], ptr_params: &[Vec<bool>], callbacks: &[bool], symbols: Option<&crate::mir::Symbols>) {
    for (i, f) in prog.fns.iter().enumerate() {
        if live[i] {
            emit::emit_sig(s, prog, f, &ptr_params[i]);
            s.push_str(";\n");
        }
    }
    extern_abi::emit_thunks(s, prog, live, callbacks);
    for (i, f) in prog.fns.iter().enumerate() {
        if live[i] {
            emit::emit_fn(s, prog, f, ptr_params, callbacks, symbols);
        }
    }
}

fn emit_entry_call(s: &mut String, prog: &MirProgram, fid: FnId, report_mode: bool, pad: &str) {
    if let Some(init) = prog.init_fn {
        let inf = &prog.fns[init.0 as usize];
        if inf.fallible {
            let _ = writeln!(s, "{pad}qq_res _ir = qq_f{}();", inf.id.0);
            if report_mode {
                let _ = writeln!(s, "{pad}if (_ir.e) {{ fflush(stdout); fprintf(stderr, \"\\x1eQQ_RET 0 %u\\n\", _ir.e); return 0; }}");
            } else {
                let _ = writeln!(s, "{pad}if (_ir.e) {{ fflush(stdout); fprintf(stderr, \"qq error 0x%08x\\n\", _ir.e); return 1; }}");
            }
        } else {
            let _ = writeln!(s, "{pad}qq_f{}();", inf.id.0);
        }
    }
    let ef = &prog.fns[fid.0 as usize];
    if ef.fallible {
        let _ = writeln!(s, "{pad}qq_res res = qq_f{}();", ef.id.0);
        if report_mode {
            let _ = writeln!(s, "{pad}fflush(stdout); fprintf(stderr, \"\\x1eQQ_RET %llu %u\\n\", (unsigned long long)res.v, res.e);\n{pad}return 0;");
        } else {
            rt::emit_entry_error(s, prog, fid, pad);
            let _ = writeln!(s, "{pad}return {};", if ef.returns_val { "(int)(res.v & 255)" } else { "0" });
        }
    } else if ef.returns_val {
        let _ = writeln!(s, "{pad}uint64_t v = qq_f{}();", ef.id.0);
        if report_mode {
            let _ = writeln!(s, "{pad}fflush(stdout); fprintf(stderr, \"\\x1eQQ_RET %llu 0\\n\", (unsigned long long)v);\n{pad}return 0;");
        } else {
            let _ = writeln!(s, "{pad}return (int)(v & 255);");
        }
    } else {
        let _ = writeln!(s, "{pad}qq_f{}();", ef.id.0);
        if report_mode {
            let _ = writeln!(s, "{pad}fflush(stdout); fprintf(stderr, \"\\x1eQQ_RET 0 0\\n\");");
        }
        let _ = writeln!(s, "{pad}return 0;");
    }
}

fn emit_rodata(s: &mut String, data: &[u8]) {
    s.push_str("static const _Alignas(16) uint8_t qq_rodata[]=");
    if data.is_empty() {
        s.push_str("{0};\n");
        return;
    }
    emit_c_bytes(s, data);
    s.push_str(";\n");
}

fn emit_c_bytes(s: &mut String, data: &[u8]) {
    s.push('"');
    let mut col = 0usize;
    for &b in data {
        if col >= 120 {
            s.push_str("\"\n\"");
            col = 0;
        }
        match b {
            b'\\' => { s.push_str("\\\\"); col += 2; }
            b'"' => { s.push_str("\\\""); col += 2; }
            b'?' => { s.push_str("\\?"); col += 2; }
            b'\n' => { s.push_str("\\n"); col += 2; }
            b'\r' => { s.push_str("\\r"); col += 2; }
            b'\t' => { s.push_str("\\t"); col += 2; }
            32..=126 => { s.push(b as char); col += 1; }
            _ => {
                // 3-digit octal never consumes a following hex digit (unlike \xHH).
                s.push('\\');
                s.push((b'0' + ((b >> 6) & 7)) as char);
                s.push((b'0' + ((b >> 3) & 7)) as char);
                s.push((b'0' + (b & 7)) as char);
                col += 4;
            }
        }
    }
    s.push('"');
}

pub(crate) fn u64_params(n: u32) -> String {
    if n == 0 { "void".into() } else { vec!["uint64_t"; n as usize].join(", ") }
}

pub(crate) fn push_u64(s: &mut String, mut v: u64) {
    let mut buf = [0u8; 20];
    let mut i = 20;
    loop {
        i -= 1;
        buf[i] = b'0' + (v % 10) as u8;
        v /= 10;
        if v == 0 { break; }
    }
    for &c in &buf[i..] {
        s.push(c as char);
    }
}

#[test]
fn test_emit_rodata_escapes_octal_trigraphs_and_wraps() {
    let mut empty = String::new();
    emit_rodata(&mut empty, &[]);
    assert_eq!(empty, "static const _Alignas(16) uint8_t qq_rodata[]={0};\n");

    let mut out = String::new();
    emit_rodata(&mut out, b"a\x005\x01a??=\"\\\n\r\t\xff");
    assert_eq!(
        out,
        "static const _Alignas(16) uint8_t qq_rodata[]=\"a\\0005\\001a\\?\\?=\\\"\\\\\\n\\r\\t\\377\";\n"
    );

    let mut wrapped = String::new();
    emit_rodata(&mut wrapped, &[b'x'; 130]);
    assert!(wrapped.contains("\"\n\""));
}
