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
 char *path = qq_cstr(a0, a1);
 int64_t rc = qq_stat_cstr(path, dst);
 free(path);
 return (uint64_t)rc;
}
"#;
