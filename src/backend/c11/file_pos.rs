use super::embedded_runtime;

pub(super) fn stat_helpers() -> &'static str {
    embedded_runtime(include_str!("../../../selfhost/src/cgen_file_stat.qq"))
}

pub(super) fn seek_helper() -> &'static str {
    embedded_runtime(include_str!("../../../selfhost/src/cgen_file_seek.qq"))
}

pub(super) const STAT: &str = r#"static uint64_t qq_stat(uint64_t kind, uint64_t a0, uint64_t a1, uint64_t out) {
 if (!out) return UINT64_MAX;
 void *dst = (void*)(uintptr_t)out;
 if (!kind) return (uint64_t)qq_file_stat(a0, dst);
 return (uint64_t)QQ_PATH_STAT((const uint8_t*)(uintptr_t)a0, a1, qq_cstr(a0, a1), dst);
}
"#;

pub(super) fn emit_reopen(s: &mut String, u: &super::Used) {
    use super::RuntimeFn::{FsLockRange, PreadFd, PwriteFd};
    if u.any(&[FsLockRange, PreadFd, PwriteFd]) {
        s.push_str(embedded_runtime(include_str!("../../../selfhost/src/cgen_win_reopen.qq")));
    }
    if u.has(FsLockRange) {
        s.push_str(embedded_runtime(include_str!("../../../selfhost/src/cgen_fs_lock_range.qq")));
    }
}

pub(super) fn emit_positioned(s: &mut String, pread: bool, pwrite: bool) {
    s.push_str(embedded_runtime(include_str!("../../../selfhost/src/cgen_positioned_io.qq")));
    if pread {
        s.push_str(
            "static inline uint64_t qq_pread_fd(uint64_t fd,uint64_t p,uint64_t n,uint64_t off){\
             return (uint64_t)qq_positioned_fd(fd,(void*)(uintptr_t)p,NULL,n,off,0);}\n",
        );
    }
    if pwrite {
        s.push_str(
            "static inline uint64_t qq_pwrite_fd(uint64_t fd,uint64_t p,uint64_t n,uint64_t off){\
             return (uint64_t)qq_positioned_fd(fd,NULL,(const void*)(uintptr_t)p,n,off,1);}\n",
        );
    }
}
