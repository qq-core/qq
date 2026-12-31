//! Reuse clean check results for the same resolved source inputs.
use super::loader::Inputs;
use crate::check::CheckOpts;
use super::init_fs::Dir;
use crate::sha256::Hasher;
use std::env;
use std::fs::File;
use std::io::Read;
use std::path::PathBuf;
use std::sync::atomic::{AtomicU64, Ordering};

static SEQ: AtomicU64 = AtomicU64::new(0);

pub(super) fn disabled(flag: bool) -> bool {
    flag || env::var("QQ_NO_CACHE").is_ok_and(|v| !v.is_empty() && v != "0")
}

fn root() -> Option<Dir> {
    let var = |name: &str| env::var_os(name).filter(|v| !v.is_empty()).map(PathBuf::from);
    let path = var("QQ_CACHE_DIR")
        .or_else(|| var("XDG_CACHE_HOME").filter(|x| x.is_absolute()).map(|x| x.join("qq/check_cache")))
        .or_else(|| var("HOME").or_else(|| var("USERPROFILE")).map(|x| x.join(".cache/qq/check_cache")))?;
    Dir::cache(&path)
}

// Bound the cache by mapping a key to a slot. A collision can only evict an old entry.
pub(super) struct Entry {
    dir: Dir,
    name: String,
    key: String,
}

impl Entry {
    fn new(h: Hasher) -> Option<Self> {
        let key = h.finish_hex();
        let name = format!("{}.ok", &key[..3]);
        Some(Entry { dir: root()?, name, key })
    }

    pub(super) fn clean(&self) -> bool {
        self.read(64).is_some_and(|data| data == self.key.as_bytes())
    }

    pub(super) fn mark_clean(&self) {
        let tmp = format!(".tmp-{}-{}", std::process::id(), SEQ.fetch_add(1, Ordering::Relaxed));
        self.dir.replace(&tmp, &self.name, self.key.as_bytes(), &[]);
    }

    fn read(&self, limit: u64) -> Option<Vec<u8>> {
        read(self.dir.open_entry(&self.name)?, limit)
    }
}

fn read(file: File, limit: u64) -> Option<Vec<u8>> {
    let meta = file.metadata().ok()?;
    if !meta.is_file() || meta.len() > limit { return None; }
    let mut raw = Vec::with_capacity(meta.len() as usize);
    file.take(limit + 1).read_to_end(&mut raw).ok()?;
    (raw.len() as u64 == meta.len()).then_some(raw)
}

#[cfg(not(unix))]
fn image(h: &mut Hasher) -> Option<()> {
    let mut f = File::open(std::env::current_exe().ok()?).ok()?;
    let mut buf = [0u8; 65536];
    loop {
        let n = f.read(&mut buf).ok()?;
        if n == 0 { return Some(()); }
        h.update(&buf[..n]);
    }
}

#[cfg(unix)]
fn image(h: &mut Hasher) -> Option<()> {
    use std::os::unix::fs::MetadataExt;
    // A rebuild or replacement changes the inode or status-change time even if mtime is restored.
    let path = if cfg!(target_os = "linux") { PathBuf::from("/proc/self/exe") } else { env::current_exe().ok()? };
    let m = std::fs::metadata(path).ok()?;
    for v in [m.dev(), m.ino(), m.ctime() as u64, m.ctime_nsec() as u64, m.len()] { h.update_u64(v); }
    Some(())
}

// Resolution has already validated the SDK, package and source paths. Hash exactly what the
// checker will see, including ordered modules and import targets, without reopening sources.
pub(super) fn check_key(input: &Inputs, roots: &[PathBuf], opts: CheckOpts) -> Option<Entry> {
    if !input.diags.items.is_empty() { return None; }
    let mut h = Hasher::new();
    h.update_lp(b"qqc-check-v5");
    image(&mut h)?;
    h.update(&[opts.warn_leaks as u8, opts.freestanding as u8, opts.stack_limit.is_some() as u8, opts.library_mode as u8]);
    h.update_u64(opts.stack_limit.unwrap_or_default());
    h.update_u64(roots.len() as u64);
    for path in roots { h.update_lp(path.as_os_str().as_encoded_bytes()); }
    input.owners.fingerprint(&mut h);
    h.update_u64(input.prog.modules.len() as u64);
    for m in &input.prog.modules {
        let file = input.sm.get(m.file);
        h.update_lp(file.path.as_ref()?.as_os_str().as_encoded_bytes());
        h.update_lp(file.src.as_bytes());
        h.update_lp(m.name.as_bytes());
        // A fallback SDK can become a local directory without changing paths or source bytes.
        h.update(&[m.is_std as u8, file.locked_package as u8, file.scoped_imports as u8]);
        h.update(&[file.in_sdk as u8, file.sdk_name.is_some() as u8]);
        if let Some(name) = &file.sdk_name { h.update_lp(name.as_bytes()); }
        h.update_u64(m.origin as u64);
        h.update_u64(m.imports.len() as u64);
        for imp in &m.imports { h.update_u64(imp.target.unwrap_or(usize::MAX) as u64); }
    }
    h.update_u64(input.sm.package_aliases.len() as u64);
    for alias in &input.sm.package_aliases {
        h.update_u64(alias.from as u64);
        h.update_u64(alias.target as u64);
        h.update_lp(alias.name.as_bytes());
    }
    Entry::new(h)
}
