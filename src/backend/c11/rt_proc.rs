use crate::mir::{DarwinLoaderOp, MirFn, MirProgram, StdProc, WinChildOp};

pub(super) fn win_child_runtime() -> &'static str {
    super::embedded_runtime(include_str!("../../../selfhost/src/cgen_win_child.qq"))
}

pub(crate) fn is_capture_proc(f: &MirFn) -> bool { f.std_proc == Some(StdProc::Capture) }

pub(crate) fn emit_capture_body(s: &mut String, f: &MirFn, fpp: &[bool]) {
    s.push_str("{\n return (uint64_t)qq_capture_proc(");
    emit_proc_args(s, f, fpp);
    s.push_str(");\n}\n");
}

pub(super) fn emit_std_proc_guard(s: &mut String, f: &MirFn, fpp: &[bool]) {
    match f.std_proc {
        Some(StdProc::RunStderr) => {
            s.push_str(" return (uint64_t)qq_run_proc_to(");
            emit_proc_args(s, f, fpp);
            s.push_str(",2);\n");
        }
        Some(StdProc::WinChild(op)) => emit_win_child_guard(s, f, op),
        Some(StdProc::DarwinLoader(op)) => emit_darwin_loader_guard(s, f, op),
        Some(StdProc::Capture | StdProc::DarwinPolicy) | None => {}
    }
}

fn emit_darwin_loader_guard(s: &mut String, f: &MirFn, op: DarwinLoaderOp) {
    const STR: &str = "(const char *)(uintptr_t)";
    const HANDLE: &str = "(void *)(uintptr_t)";
    let (call, casts): (&str, &[&str]) = match op {
        DarwinLoaderOp::Open => (
            "extern void *dlopen(const char *, int);\n return (uint64_t)(uintptr_t)dlopen(", &[STR, "(int32_t)"],
        ),
        DarwinLoaderOp::Lookup => (
            "extern void *dlsym(void *, const char *);\n return (uint64_t)(uintptr_t)dlsym(", &[HANDLE, STR],
        ),
        DarwinLoaderOp::Close => ("extern int dlclose(void *);\n return (uint64_t)(int64_t)dlclose(", &[HANDLE]),
    };
    s.push_str("#if defined(__APPLE__) && defined(__ENVIRONMENT_MAC_OS_X_VERSION_MIN_REQUIRED__)\n ");
    s.push_str(call);
    emit_args(s, f, |i| casts[i]);
    s.push_str(");\n#endif\n");
}

fn emit_win_child_guard(s: &mut String, f: &MirFn, op: WinChildOp) {
    let (name, casts): (&str, &[&str]) = match op {
        WinChildOp::Spawn | WinChildOp::SpawnAux => (
            "spawn",
            &["(const void*)(uintptr_t)", "(const void*)(uintptr_t)", "", "(void*)(uintptr_t)"],
        ),
        WinChildOp::Wait => ("wait", &["", "", "(void*)(uintptr_t)"]),
        WinChildOp::Terminate => ("terminate", &["", "(uint32_t)"]),
        WinChildOp::Close => ("close", &[""]),
    };
    for (guard, prefix, skip) in [
        ("#ifdef QQ_WIN_CHILD", "qq_win_child_", WinChildOp::SpawnAux),
        ("#elif defined(QQ_POSIX_CHILD)", "qq_posix_child_", WinChildOp::Close),
    ] {
        s.push_str(guard);
        s.push('\n');
        if op == skip { continue; }
        if f.returns_val { s.push_str(" return (uint64_t)"); }
        s.push_str(prefix);
        s.push_str(name);
        s.push('(');
        emit_args(s, f, |i| casts[i]);
        if skip == WinChildOp::Close && matches!(op, WinChildOp::Spawn | WinChildOp::SpawnAux) {
            s.push_str(if op == WinChildOp::SpawnAux { ",1" } else { ",0" });
        }
        s.push_str(");\n");
        if !f.returns_val { s.push_str(" return;\n"); }
    }
    s.push_str("#endif\n");
}

fn emit_proc_args(s: &mut String, f: &MirFn, fpp: &[bool]) {
    emit_args(s, f, |i| if fpp[i] { "(uint64_t)(uintptr_t)" } else { "" });
}

fn emit_args(s: &mut String, f: &MirFn, cast: impl Fn(usize) -> &'static str) {
    for (i, &p) in f.params.iter().enumerate() {
        if i > 0 { s.push(','); }
        s.push_str(cast(i));
        s.push('r');
        super::push_u64(s, u64::from(p.0));
    }
}

/// C11 `qq_chmod_exec`: preserves existing permission bits, sets execute bits only where
/// read bits exist, and rejects final symlinks including trailing `/` or `/.` aliases.
pub(crate) const C11_CHMOD_EXEC: &str = "\
static int64_t qq_chmod_exec(uint64_t p, uint64_t n) {
 if (!n || n == UINT64_MAX) return -1;
 const uint8_t *b = (const uint8_t*)(uintptr_t)p;
 for (uint64_t i = 0; i < n; i++) if (!b[i]) return -1;
 uint64_t t = n; int need_dir = 0;
 while (t > 1) {
  if (b[t - 1] == '/') { need_dir = 1; t--; }
  else if (t >= 2 && b[t - 2] == '/' && b[t - 1] == '.') { need_dir = 1; t -= 2; }
  else break;
 }
 if (!t && b[0] == '/') t = 1;
 char *r = qq_cstr(p, t);
 int64_t rc = -1;
#ifdef _WIN32
 DWORD attr = GetFileAttributesA(r);
 if (attr != INVALID_FILE_ATTRIBUTES && !(attr & FILE_ATTRIBUTE_REPARSE_POINT) && (!need_dir || (attr & FILE_ATTRIBUTE_DIRECTORY))) rc = 0;
#elif defined(__linux__)
 int fd = open(r, O_PATH | O_NOFOLLOW | O_CLOEXEC);
 if (fd >= 0) {
  struct stat st;
  if (fstat(fd, &st) == 0 && !S_ISLNK(st.st_mode) && (!need_dir || S_ISDIR(st.st_mode))) {
   mode_t m = (st.st_mode & 07777) | ((st.st_mode & 0444) >> 2);
   char fp[64];
   snprintf(fp, sizeof(fp), \"/proc/self/fd/%d\", fd);
   if (chmod(fp, m) == 0) rc = 0;
   else if (errno == ENOENT || errno == ENOTDIR) {
    int rfd = open(r, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
    if (rfd >= 0) {
     struct stat st2;
     if (fstat(rfd, &st2) == 0 && !S_ISLNK(st2.st_mode) && st2.st_dev == st.st_dev && st2.st_ino == st.st_ino && fchmod(rfd, m) == 0) rc = 0;
     close(rfd);
    }
   }
  }
  close(fd);
 }
#elif defined(__APPLE__)
 int fd = open(r, O_EVTONLY | O_NOFOLLOW | O_CLOEXEC);
 if (fd >= 0) {
  struct stat st;
  if (fstat(fd, &st) == 0 && !S_ISLNK(st.st_mode) && (!need_dir || S_ISDIR(st.st_mode))) {
   mode_t m = (st.st_mode & 07777) | ((st.st_mode & 0444) >> 2);
   if (fchmod(fd, m) == 0) rc = 0;
  }
  close(fd);
 }
#else
 int fd = open(r, O_RDONLY | O_NOFOLLOW | O_NONBLOCK | O_CLOEXEC);
 if (fd >= 0) {
  struct stat st;
  if (fstat(fd, &st) == 0 && !S_ISLNK(st.st_mode) && (!need_dir || S_ISDIR(st.st_mode))) {
   mode_t m = (st.st_mode & 07777) | ((st.st_mode & 0444) >> 2);
   if (fchmod(fd, m) == 0) rc = 0;
  }
  close(fd);
 }
#endif
 free(r); return rc;
}
";

/// Adapt integer guest addresses to the shared process helpers.
pub(super) fn emit_process_runtime(s: &mut String, run: bool, capture: bool) {
    if run {
        s.push_str(r"static uint64_t qq_run_proc_to(uint64_t ptrs, uint64_t lens, uint64_t argc, int out) {
#ifdef QQ_WIN_LAUNCH
 return (uint64_t)qq_win_run((const void*)(uintptr_t)ptrs, (const void*)(uintptr_t)lens, argc, out >= 0);
#elif defined(_WIN32)
 (void)ptrs; (void)lens; (void)argc; (void)out;
 return UINT64_MAX;
#else
 if (!argc) return UINT64_MAX;
 if (QQ_UNLIKELY(argc >= SIZE_MAX / sizeof(char*) - 1)) qq_trap(0x12);
 char **av = (char**)malloc(((size_t)argc + 1) * sizeof(char*));
 if (QQ_UNLIKELY(!av)) qq_trap(0x12);
 for (uint64_t i = 0; i < argc; i++) {
  uint64_t pi, li;
  memcpy(&pi, (const uint8_t*)(uintptr_t)ptrs + i * 8, 8);
  memcpy(&li, (const uint8_t*)(uintptr_t)lens + i * 8, 8);
  av[i] = qq_cstr(pi, li);
 }
 av[argc] = NULL;
 return (uint64_t)qq_run_argv(av, argc, out);
#endif
}
#define qq_run_proc(ptrs, lens, argc) qq_run_proc_to((ptrs), (lens), (argc), -1)
");
    }
    if !capture { return; }
    s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_capture.qq")));
    s.push_str(super::embedded_runtime(include_str!("../../../selfhost/src/cgen_win_capture.qq")));
    s.push_str("\
static int64_t qq_capture_proc(uint64_t ptrs, uint64_t lens, uint64_t argc, uint64_t max_b, uint64_t out_p) {
 uint64_t res[5] = {0, 0, 0, 0, 0};
 if (!out_p) return -1;
 memcpy((void*)(uintptr_t)out_p, res, sizeof(res));
#ifdef QQ_WIN_LAUNCH
 return qq_win_capture((const void*)(uintptr_t)ptrs, (const void*)(uintptr_t)lens,
                       argc, max_b, (void*)(uintptr_t)out_p);
#elif defined(_WIN32)
 (void)ptrs; (void)lens; (void)argc; (void)max_b;
 return -3;
#else
 if (!argc || argc >= ((uint64_t)((size_t)-1) / sizeof(char*)) - 1) return -1;
 char **av = (char**)malloc(((size_t)argc + 1) * sizeof(char*));
 if (!av) return -3;
 for (uint64_t i = 0; i < argc; i++) {
  uint64_t pi, li;
  memcpy(&pi, (const uint8_t*)(uintptr_t)ptrs + i * 8, 8);
  memcpy(&li, (const uint8_t*)(uintptr_t)lens + i * 8, 8);
  av[i] = qq_cstr(pi, li);
 }
 av[argc] = NULL;
 return qq_capture_argv(av, argc, max_b, (void*)(uintptr_t)out_p);
#endif
}
");
}

pub(super) const C11_CPU_COUNT: &str = r"#if defined(_WIN32)
#include <windows.h>
#elif defined(__linux__)
#include <sched.h>
#endif
static uint64_t qq_cpu_count(void){
#if defined(_WIN32)
 DWORD n=GetActiveProcessorCount(0xffff);
#elif defined(__linux__) && defined(CPU_COUNT_S)
 cpu_set_t mask[64];
 int n=0;
 for(size_t len=sizeof(mask[0]);len<=sizeof(mask);len*=2){
  if(sched_getaffinity(0,len,mask)==0){n=CPU_COUNT_S(len,mask);break;}
 }
#else
 long n=sysconf(_SC_NPROCESSORS_ONLN);
#endif
 return n>0?(uint64_t)n:1ULL;
}
";

pub(super) fn emit_entry_error(s: &mut String, prog: &MirProgram, fid: crate::types::FnId, pad: &str) {
    use std::fmt::Write;
    let _ = writeln!(s, "{pad}if (res.e) {{ fflush(stdout); switch (res.e) {{");
    if prog.main_fn == Some(fid) {
        for code in &prog.main_errors {
            let Some(name) = prog.err_tags.get(code) else { continue };
            let _ = writeln!(s, "{pad} case {code}u: fputs(\"qq error: {name}\\n\", stderr); break;");
        }
    }
    let _ = writeln!(s, "{pad} default: fprintf(stderr, \"qq error 0x%08x\\n\", res.e);\n{pad}}} return 1; }}");
}
