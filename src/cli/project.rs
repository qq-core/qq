use super::{pkg_lock, pkg_policy::UnsafePolicy};
use std::borrow::Cow;
use std::collections::BTreeMap;
use std::env;
use std::fs;
use std::path::{Component, Path, PathBuf};

#[path = "project_workspace.rs"]
mod workspace;

#[derive(Debug, Clone)]
pub struct Manifest {
    pub root: PathBuf,
    pub entry: PathBuf,
    explicit_entry: bool,
    pub src_dir: PathBuf,
    pub std_dir: Option<PathBuf>,
    pub allow_unsafe: UnsafePolicy,
    pub deps: BTreeMap<String, String>,
    pub lock_root: PathBuf,
    pub siblings: Vec<PathBuf>,
    pub dev_deps: BTreeMap<String, String>,
    pub include_dev: bool,
}

impl Manifest {
    pub(super) fn activate_dev(&mut self) {
        self.include_dev = true;
        for (name, spec) in &self.dev_deps {
            self.deps.entry(name.clone()).or_insert_with(|| spec.clone());
        }
    }

    pub(super) fn require_entry(&self) -> Result<(), String> {
        if !self.entry.is_file() {
            return Err(format!("missing project entry: {}", self.entry.display()));
        }
        if !self.explicit_entry && self.entry.parent().is_some_and(|dir| nested_package(dir, &self.root)) {
            return Err(format!("project entry belongs to a nested package: {}", self.entry.display()));
        }
        Ok(())
    }

    pub fn discover(start: &Path) -> Result<Option<Self>, String> {
        Self::nearest(start, None, false)
    }

    pub(super) fn nearest(start: &Path, stop: Option<&Path>, project: bool) -> Result<Option<Self>, String> {
        Ok(Self::nearest_with_text(start, stop, project)?.map(|(manifest, _)| manifest))
    }

    pub(super) fn nearest_with_text(start: &Path, stop: Option<&Path>, project: bool) -> Result<Option<(Self, String)>, String> {
        let mut dir = if start.is_file() {
            let Some(p) = start.parent() else { return Ok(None); };
            p.to_path_buf()
        } else {
            start.to_path_buf()
        };
        loop {
            let root = if dir.as_os_str().is_empty() { Path::new(".") } else { &dir };
            if Some(root) == stop { return Ok(None); }
            let cand = root.join("qq.toml");
            if let Ok(meta) = fs::symlink_metadata(&cand) {
                if meta.file_type().is_symlink() {
                    return Err(format!("refusing symlinked manifest: {}", cand.display()));
                }
                if meta.file_type().is_file() {
                    let text = pkg_lock::read_metadata(&cand)
                        .map_err(|e| format!("cannot read {}: {e}", cand.display()))?;
                    if !text.is_empty() {
                        return Ok(Some((parse_manifest(root, &text, project)?, text)));
                    }
                }
            }
            // Preserve named paths, including symlink/.., until only the cwd or its parents remain.
            if root.is_relative() && !root.components().any(|part| matches!(part, Component::Normal(_))) {
                dir = fs::canonicalize(root).map_err(|e| format!("canonicalize {}: {e}", root.display()))?;
            }
            if !dir.pop() {
                return Ok(None);
            }
        }
    }
}

pub(super) fn nested_manifest(dir: &Path) -> bool {
    fs::symlink_metadata(dir.join("qq.toml"))
        .is_ok_and(|meta| meta.is_file() && meta.len() != 0)
}

pub(super) fn nested_package(dir: &Path, package: &Path) -> bool {
    dir.ancestors().take_while(|path| *path != package).any(nested_manifest)
}

fn safe_manifest_path(root: &Path, val: &str) -> Option<PathBuf> {
    let rel = super::pkg_tree::relative(val).ok()?;
    let rc = fs::canonicalize(root).ok()?;
    let mut cur = root.to_path_buf();
    for c in Path::new(rel.as_ref()).components() {
        cur.push(c);
        if let Ok(meta) = fs::symlink_metadata(&cur)
            && (meta.is_symlink() || !fs::canonicalize(&cur).ok()?.starts_with(&rc))
        {
            return None;
        }
    }
    Some(cur)
}

#[derive(Default)]
pub(super) struct ProjectPaths<'a> {
    entry: Option<Cow<'a, str>>,
    pub(super) src_dir: Option<Cow<'a, str>>,
    std_dir: Option<Cow<'a, str>>,
}

// Read the same root fields for a project, a live dependency and a locked snapshot.
pub(super) fn project_paths(text: &str) -> Result<ProjectPaths<'_>, String> {
    let mut paths = ProjectPaths::default();
    let mut lines = pkg_lock::fields(text);
    while let Some(raw) = lines.next() {
        if raw.starts_with('[') { break; }
        let eq = pkg_lock::unquoted(raw, b'=').ok_or("bad_manifest")?;
        let (key, tail) = pkg_lock::component(&raw[..eq])?;
        let value = raw[eq + 1..].trim();
        let path = match (key.as_ref(), tail) {
            ("entry", "") => &mut paths.entry,
            ("src" | "src_dir", "") => &mut paths.src_dir,
            ("std", "") => &mut paths.std_dir,
            _ => {
                // A nested array can start a line with '[' without starting a table.
                pkg_lock::value(value, &mut lines, "bad_manifest")?;
                continue;
            }
        };
        if !value.starts_with(['"', '\'']) { return Err("bad_manifest".into()); }
        let val = pkg_lock::scalar(value)?;
        if !val.is_empty() { *path = Some(val); }
    }
    Ok(paths)
}

fn parse_manifest(root: &Path, text: &str, project: bool) -> Result<Manifest, String> {
    let mp = |val: &str| {
        safe_manifest_path(root, val)
            .ok_or_else(|| format!("unsafe or escaping path in {}/qq.toml: '{val}'", root.display()))
    };
    if !project {
        workspace::validate_prefix(text).map_err(|e| format!("{}/qq.toml: {e}", root.display()))?;
    }
    let paths = project_paths(text).map_err(|e| format!("{}/qq.toml: {e}", root.display()))?;
    let entry = paths.entry.as_deref().unwrap_or("src/main.qq");
    if entry.ends_with('/') || entry.rsplit('/').next() == Some(".") {
        return Err(format!("invalid entry path in {}/qq.toml", root.display()));
    }
    let (deps, dev_deps, allow_unsafe) = if project {
        pkg_lock::tables(text).map_err(|e| format!("{}/qq.toml: {e}", root.display()))?
    } else { Default::default() };
    let (lock_root, siblings) = if project {
        workspace::lock_root(root, text)?
    } else {
        (root.to_path_buf(), Vec::new())
    };
    // Check the paths the manifest selected, including any defaults still in use.
    Ok(Manifest {
        root: root.to_path_buf(),
        entry: mp(entry)?,
        explicit_entry: paths.entry.is_some(),
        src_dir: mp(paths.src_dir.as_deref().unwrap_or("src"))?,
        std_dir: paths.std_dir.as_deref().map(mp).transpose()?,
        allow_unsafe,
        deps,
        lock_root,
        siblings,
        dev_deps,
        include_dev: false,
    })
}

// An implicit output can share a name with an unrelated project file.
fn executable_header(mut file: fs::File) -> std::io::Result<bool> {
    use std::io::{Read, Seek, SeekFrom};
    let mut head = [0; 64];
    file.read_exact(&mut head)?;
    if cfg!(windows) {
        let offset = u32::from_le_bytes(head[60..].try_into().unwrap());
        if !head.starts_with(b"MZ") || offset < 64 { return Ok(false); }
        file.seek(SeekFrom::Start(offset.into()))?;
        file.read_exact(&mut head[..24])?;
        // Require an executable image without the DLL flag.
        let flags = u16::from_le_bytes([head[22], head[23]]);
        return Ok(&head[..4] == b"PE\0\0" && flags & 0x2002 == 2);
    }
    if head.starts_with(b"\xcf\xfa\xed\xfe") { return Ok(head[12..16] == [2, 0, 0, 0]); }
    if !head.starts_with(b"\x7fELF") || head[5..7] != [1, 1] || !matches!(&head[16..18], [2 | 3, 0]) {
        return Ok(false);
    }
    // PIE executables and shared libraries both use ET_DYN.
    Ok(match head[4] {
        1 => head[24..28] != [0; 4],
        2 => head[24..32] != [0; 8],
        _ => false,
    })
}

// Match the selfhost rule for an explicit project entry or a root-level main.qq.
pub(super) fn explicit_project(src: &Path) -> Option<String> {
    use std::io::ErrorKind::{NotADirectory, NotFound};
    let cwd = env::current_dir().ok()?;
    let (mf, text) = Manifest::nearest_with_text(&cwd, None, false).ok()??;
    let entry = match fs::symlink_metadata(&mf.entry) {
        Ok(info) if info.is_file() => {
            if !mf.explicit_entry && nested_package(mf.entry.parent()?, &mf.root) { return None; }
            mf.entry
        }
        Err(e) if !mf.explicit_entry && matches!(e.kind(), NotFound | NotADirectory) => {
            let flat = mf.root.join("main.qq");
            if !fs::symlink_metadata(&flat).ok()?.is_file() { return None; }
            flat
        }
        _ => return None,
    };
    (src.canonicalize().ok()? == entry.canonicalize().ok()?).then_some(text)
}

pub(super) fn replaces_source(sm: &crate::span::SourceMap, out: &Path) -> bool {
    let fold = cfg!(any(windows, target_os = "macos"));
    let mut sources = sm.files.iter().filter_map(|f| f.path.as_deref())
        .filter(|src| fold || out.file_name() == src.file_name()).peekable();
    if sources.peek().is_none() || !fs::symlink_metadata(out).is_ok_and(|m| m.is_file()) { return false; }
    let Ok(key) = out.canonicalize() else { return true };
    sources.any(|src| src.canonicalize().is_ok_and(|path| {
        path == key || fold && path.as_os_str().eq_ignore_ascii_case(key.as_os_str())
    }))
}

pub(super) fn build_output(mut name: String) -> Result<PathBuf, String> {
    if cfg!(windows) { name.push_str(".exe"); }
    let usable = !(cfg!(windows) && is_win_dev_seg(&name)) && match fs::symlink_metadata(&name) {
        Err(e) => e.kind() == std::io::ErrorKind::NotFound,
        Ok(meta) if meta.is_file() => fs::File::open(&name).and_then(executable_header).unwrap_or(false),
        Ok(_) => false,
    };
    if usable { Ok(PathBuf::from(name)) }
    else { Err(format!("cannot use '{name}' as the package executable. Choose a path with -o.")) }
}

fn is_win_dev_seg(seg: &str) -> bool {
    let base = seg.split_once('.').map_or(seg, |(head, _)| head).trim_end_matches(' ');
    let b = base.as_bytes();
    match b.len() {
        3 => matches!(&[b[0] | 32, b[1] | 32, b[2] | 32], b"con" | b"prn" | b"aux" | b"nul"),
        4 => matches!(b[3], b'1'..=b'9') && matches!(&[b[0] | 32, b[1] | 32, b[2] | 32], b"com" | b"lpt"),
        5 if b[3] == 0xc2 && matches!(b[4], 0xb9 | 0xb2 | 0xb3) => {
            matches!(&[b[0] | 32, b[1] | 32, b[2] | 32], b"com" | b"lpt")
        }
        6 => base.eq_ignore_ascii_case("CONIN$") || base.eq_ignore_ascii_case("CLOCK$"),
        7 => base.eq_ignore_ascii_case("CONOUT$"),
        _ => false,
    }
}

pub fn is_safe_rel_import(s: &str) -> bool {
    if s.is_empty() || s.starts_with('/') || s.ends_with('/') { return false; }
    let mut segs = 0usize;
    for seg in s.split('/') {
        segs += 1;
        if seg.is_empty() || seg.len() > 255 || segs > 64 || seg == "." || seg == ".." { return false; }
        if seg.bytes().any(|b| b <= 0x1f || b == 0x7f || matches!(b, b'\\' | b':')) { return false; }
        if seg.ends_with('.') || seg.ends_with(' ') || is_win_dev_seg(seg) { return false; }
    }
    true
}

pub(super) fn sdk_query_file(base: &Path, rel: &str) -> Result<Option<PathBuf>, String> {
    // Appending .qq can make a valid SDK filename too long. Still try the literal name.
    if !is_safe_rel_import(rel) { return Ok(None); }
    let p = base.join(rel);
    if !fs::symlink_metadata(&p).is_ok_and(|m| m.file_type().is_file()) {
        return Ok(None);
    }
    let base_canon = fs::canonicalize(base).map_err(|e| format!("canonicalize {}: {e}", base.display()))?;
    let pc = fs::canonicalize(&p).map_err(|e| format!("canonicalize {}: {e}", p.display()))?;
    if !pc.starts_with(&base_canon) {
        return Err(format!("import escapes root: '{rel}'"));
    }
    Ok(Some(pc))
}

// Loader probes often revisit the same physical directory. Keep this cache
// per load so symlink checks remain fresh across compiler invocations.
pub(super) fn safe_join_file_cached(
    base: &Path,
    rel: &str,
    canon_bases: &mut std::collections::HashMap<PathBuf, PathBuf>,
) -> Result<Option<PathBuf>, String> {
    if !is_safe_rel_import(rel) {
        return Err(format!("unsafe import path '{rel}'"));
    }
    let p = base.join(rel);
    if !fs::symlink_metadata(&p).is_ok_and(|m| m.file_type().is_file()) { return Ok(None); }
    let base_canon = match canon_bases.entry(base.to_path_buf()) {
        std::collections::hash_map::Entry::Occupied(e) => e.into_mut(),
        std::collections::hash_map::Entry::Vacant(e) => {
            let c = fs::canonicalize(base).map_err(|e| format!("canonicalize {}: {e}", base.display()))?;
            e.insert(c)
        }
    };
    let pc = fs::canonicalize(&p).map_err(|e| format!("canonicalize {}: {e}", p.display()))?;
    if !pc.starts_with(base_canon.as_path()) { return Err(format!("import escapes root: '{rel}'")); }
    Ok(Some(pc))
}

#[cfg(unix)]
fn safe_owned_meta(m: &fs::Metadata, expected_uid: Option<u32>) -> bool {
    use std::os::unix::fs::MetadataExt;
    let mode = m.mode();
    if (mode & 0o002) != 0 || (mode & 0o6000) != 0 { return false; }
    expected_uid.is_none_or(|uid| m.uid() == uid || m.uid() == 0)
}

#[cfg(not(unix))]
fn safe_owned_meta(_m: &fs::Metadata, _expected_uid: Option<u32>) -> bool { true }

pub(super) fn exe_owner_uid(path: &Path) -> Option<u32> {
    #[cfg(unix)]
    {
        use std::os::unix::fs::MetadataExt;
        fs::symlink_metadata(path).ok().map(|m| m.uid())
    }
    #[cfg(not(unix))]
    {
        let _ = path;
        None
    }
}

pub(super) fn trusted_real_dir(path: &Path, expected_uid: Option<u32>) -> bool {
    fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_dir() && safe_owned_meta(&m, expected_uid))
}

pub(super) fn trusted_real_file(path: &Path, expected_uid: Option<u32>) -> bool {
    fs::symlink_metadata(path).is_ok_and(|m| m.file_type().is_file() && safe_owned_meta(&m, expected_uid))
}

pub(super) fn trusted_std_under(root: &Path, expected_uid: Option<u32>) -> Option<PathBuf> {
    if !trusted_real_dir(root, expected_uid) { return None; }
    let std = root.join("std");
    if trusted_real_dir(&std, expected_uid) && trusted_real_file(&std.join("math.qq"), expected_uid) {
        return Some(std);
    }
    let share = root.join("share");
    let share_qq = share.join("qq");
    let share_std = share_qq.join("std");
    if trusted_real_dir(&share, expected_uid)
        && trusted_real_dir(&share_qq, expected_uid)
        && trusted_real_dir(&share_std, expected_uid)
        && trusted_real_file(&share_std.join("math.qq"), expected_uid)
    {
        return Some(share_std);
    }
    None
}

// Native commands and delegation must select the same SDK before looking for bin/qq.
pub(super) fn trusted_install(dir: &Path, uid: Option<u32>) -> Option<(&Path, PathBuf)> {
    let depths = if dir.ends_with("bin") { [1, 2, 3] } else { [2, 1, 3] };
    for depth in depths {
        if let Some(root) = dir.ancestors().nth(depth)
            && let Some(std_dir) = trusted_std_under(root, uid)
        {
            return Some((root, std_dir));
        }
    }
    None
}

fn env_std_dir() -> Option<PathBuf> {
    let path = PathBuf::from(env::var("QQ_STD").ok()?);
    path.is_dir().then_some(path)
}

fn installed_std_dir() -> Option<PathBuf> {
    let seed = fs::canonicalize(env::current_exe().ok()?).ok()?;
    trusted_install(seed.parent()?, exe_owner_uid(&seed)).map(|(_, sdk)| sdk)
}

#[derive(Clone, Copy, Default)]
pub(super) enum SdkLookup<'a> {
    #[default]
    Auto,
    NoInstalled,
    Explicit(&'a Path),
}

pub(super) struct StdDirs {
    pub source: Option<PathBuf>,
    pub trusted: Option<PathBuf>,
}

pub(super) fn find_std_dirs(manifest: Option<&Manifest>, lookup: SdkLookup<'_>) -> StdDirs {
    let explicit = match lookup {
        SdkLookup::Explicit(path) => Some(path.to_path_buf()),
        _ => env_std_dir(),
    };
    if let Some(dir) = explicit {
        return StdDirs { source: Some(dir.clone()), trusted: Some(dir) };
    }
    // A manifest can select sources without granting them trusted SDK status.
    let trusted = if matches!(lookup, SdkLookup::NoInstalled) { None } else { installed_std_dir() };
    let source = manifest.and_then(|m| m.std_dir.as_ref()).filter(|dir| dir.is_dir()).cloned()
        .or_else(|| trusted.clone()).or_else(|| local_std_dir(manifest));
    StdDirs { source, trusted }
}

fn local_std_dir(manifest: Option<&Manifest>) -> Option<PathBuf> {
    if let Some(m) = manifest
        && let Some(local) = safe_manifest_path(&m.root, "std") && local.is_dir()
    {
        return Some(local);
    }
    if let Ok(cwd) = env::current_dir()
        && let Some(local) = safe_manifest_path(&cwd, "std")
        && fs::symlink_metadata(&local).is_ok_and(|m| m.file_type().is_dir())
    {
        return Some(local);
    }
    None
}

pub(super) fn check_sdk_version(std_dir: &Path) -> Result<(), String> {
    let marker = std_dir.join("_sdk.qq");
    let Ok(meta) = fs::symlink_metadata(&marker) else { return Ok(()); };
    if !meta.is_file() { return Ok(()); }
    let Ok(text) = fs::read_to_string(&marker) else { return Ok(()); };
    let Some(ver) = parse_sdk_version(&text) else { return Ok(()); };
    let want = env!("CARGO_PKG_VERSION");
    if ver != want {
        return Err(format!(
            "qq: incompatible stdlib in '{}' (SDK version '{ver}', compiler version '{want}'), \
             update QQ_STD or reinstall qq",
            std_dir.display()
        ));
    }
    Ok(())
}

fn parse_sdk_version(text: &str) -> Option<&str> {
    for raw in text.lines() {
        let line = raw.trim();
        let Some(rest) = line.strip_prefix("const _SDK_VERSION") else { continue };
        let Some((_, rhs)) = rest.split_once('=') else { continue };
        let val = rhs.trim();
        if let Some(inner) = val.strip_prefix('"').and_then(|s| s.strip_suffix('"')) {
            return Some(inner);
        }
    }
    None
}

mod init;
pub(super) use init::cmd_init;

mod check_groups;
pub(super) use check_groups::{check_groups, input_dir};

#[cfg(test)]
mod path_tests {
    use super::is_safe_rel_import;

    #[test]
    fn safe_rel_import_matches_path_hardening() {
        for bad in [
            "", "/", ".", "..", "./pkg/x", "a/./b", "../a", "a/../b", "a/..", "a//b", "dir/", "dir//",
            "a\\b", "\\a", "a:", "C:foo", "a/b\x00", "a\tb", "a/\x01b", "a/\x07b", "a/\x1b[31m", "a/\x1fb", "a/\x7fb",
            "a\nb", "a\rb", "a/x.", "a/x ", "a/.. ", "a/...",
            "CON", "con", "Con.qq", "con.tar.gz", "a/CON/b", "a/con.qq", "PRN", "prn.qq",
            "AUX", "aux.txt", "a/AUX/b", "NUL", "nul.qq", "a/NUL/b",
            "COM1", "com9.qq", "a/COM1/b", "LPT1", "lpt9.qq", "a/LPT9/b",
            "CONIN$.c", "src/CONOUT$.c", "src/CLOCK$.c", "src/COM¹.c", "src/LPT².c",
            "CON .qq", "NUL   .tar.gz", "a/COM1 .qq/x", "a/lpt2 .log",
        ] {
            assert!(!is_safe_rel_import(bad), "must reject {bad:?}");
        }
        assert!(is_safe_rel_import(&vec!["a"; 64].join("/")));
        assert!(!is_safe_rel_import(&vec!["a"; 65].join("/")));
        for part in ["a".repeat(255), "界".repeat(85)] {
            assert!(is_safe_rel_import(&format!("src/{part}/file.qq")));
            assert!(!is_safe_rel_import(&format!("src/{part}x/file.qq")));
        }
        for ok in [
            "src", "src/main.qq", "a/b.qq", "a/..b", "app#1/start.qq", "code#1=app",
            "CONSOLE", "NULL", "AUXILIARY", "PRINTER", "COM0", "COM10", "LPT0", "LPT10",
            "context.qq", "a/connect/b", ".con", ".nul", "a/.com1/b", "my_con.qq", "con1.qq",
        ] {
            assert!(is_safe_rel_import(ok), "must accept {ok:?}");
        }
    }
}
