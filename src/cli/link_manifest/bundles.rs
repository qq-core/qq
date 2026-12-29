use super::Spec;
use std::collections::BTreeSet;
use std::collections::hash_map::RandomState;
use std::fs;
use std::hash::{BuildHasher, Hash, Hasher};
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicU64, Ordering};
use std::time::{SystemTime, UNIX_EPOCH};

const MAX_DEPTH: usize = 64;
const MAX_INPUTS: usize = 65536;
static NEXT: AtomicU64 = AtomicU64::new(0);

fn stage_name() -> String {
    let mut hash = RandomState::new().build_hasher();
    std::process::id().hash(&mut hash);
    NEXT.fetch_add(1, Ordering::Relaxed).hash(&mut hash);
    SystemTime::now()
        .duration_since(UNIX_EPOCH)
        .unwrap_or_default()
        .as_nanos()
        .hash(&mut hash);
    format!("qq-bundle-{:016x}", hash.finish())
}

#[cfg(unix)]
fn create_stage_dir(path: &Path) -> std::io::Result<()> {
    use std::os::unix::fs::DirBuilderExt;
    let mut builder = fs::DirBuilder::new();
    builder.mode(0o700).create(path)
}

#[cfg(not(unix))]
fn create_stage_dir(path: &Path) -> std::io::Result<()> {
    fs::create_dir(path)
}

fn safe_stage_bases(temp: &Path, package_roots: &[PathBuf]) -> Vec<PathBuf> {
    let mut candidates = vec![temp.to_path_buf()];
    #[cfg(unix)]
    candidates.extend([PathBuf::from("/tmp"), PathBuf::from("/var/tmp")]);
    #[cfg(windows)]
    if let Some(root) = std::env::var_os("SystemRoot") {
        candidates.push(PathBuf::from(root).join("Temp"));
    }

    let mut bases = Vec::new();
    for candidate in candidates {
        let Ok(path) = fs::canonicalize(candidate) else {
            continue;
        };
        if path.to_str().is_some_and(|text| !text.contains('='))
            && !package_roots.iter().any(|root| path.starts_with(root))
            && !bases.contains(&path)
        {
            bases.push(path);
        }
    }
    bases
}

fn create_stage_root_at(temp: &Path, package_roots: &[PathBuf]) -> Result<PathBuf, String> {
    for base in safe_stage_bases(temp, package_roots) {
        for _ in 0..64 {
            let path = base.join(stage_name());
            match create_stage_dir(&path) {
                Ok(()) => return Ok(path),
                Err(error) if error.kind() == std::io::ErrorKind::AlreadyExists => continue,
                Err(error)
                    if matches!(
                        error.kind(),
                        std::io::ErrorKind::NotFound | std::io::ErrorKind::PermissionDenied
                    ) =>
                {
                    break;
                }
                Err(error) => return Err(format!("link_stage:{}: {error}", path.display())),
            }
        }
    }
    Err("link_stage_create".into())
}

fn create_stage_root(package_roots: &[PathBuf]) -> Result<PathBuf, String> {
    create_stage_root_at(&std::env::temp_dir(), package_roots)
}

pub(super) fn valid_bundle_path(path: &str, is_dir: bool) -> bool {
    if is_dir && path == "." {
        return true;
    }
    crate::cli::project::is_safe_rel_import(path)
        && !path.split('/').any(crate::cli::pkg_tree::sensitive)
        && !path.chars().any(|c| matches!(c, '\\' | ':'))
        && path.split('/').all(|part| {
            !matches!(part, ".git" | "target" | ".DS_Store" | "qq.lock")
                && !matches!(part.as_bytes()[0], b'-' | b'@')
                && !part.contains('@')
        })
        && (is_dir || (path.ends_with(".c") && path != ".c" && !path.ends_with("/.c")))
}

#[derive(Debug, Eq, Ord, PartialEq, PartialOrd)]
enum BundleOrigin {
    Live(PathBuf),
    Pinned {
        pin: String,
        digest: String,
        empty_dirs: Vec<PathBuf>,
    },
}

#[derive(Debug, Eq, Ord, PartialEq, PartialOrd)]
struct BundleIdentity {
    origin: BundleOrigin,
    sources: Vec<String>,
    includes: Vec<String>,
    header_queries: Vec<String>,
}

#[derive(Default)]
pub struct BundleStage {
    roots: Vec<PathBuf>,
    staged: BTreeSet<BundleIdentity>,
}

impl Drop for BundleStage {
    fn drop(&mut self) {
        for root in &self.roots {
            let _ = fs::remove_dir_all(root);
        }
    }
}

impl BundleStage {
    fn first(&mut self, origin: BundleOrigin, spec: &Spec) -> bool {
        self.staged.insert(BundleIdentity {
            origin,
            sources: spec.c_sources.clone(),
            includes: spec.include_dirs.clone(),
            header_queries: spec.pkg_config_headers.clone(),
        })
    }

    fn create(
        &mut self,
        root: PathBuf,
        package_roots: &[PathBuf],
        expected_sha: Option<&str>,
    ) -> Result<(PathBuf, String, Vec<PathBuf>), String> {
        let (before, bundle_before) = crate::cli::pkg_tree::hash_package_hashes(&root)?;
        if expected_sha.is_some_and(|sha| sha != before) {
            return Err("sha_mismatch".into());
        }
        let mut roots = package_roots.to_vec();
        if !roots.contains(&root) {
            roots.push(root.clone());
        }
        let stage_root = create_stage_root(&roots)?;
        let path = stage_root.join("package");
        if let Err(error) = create_stage_dir(&path) {
            let _ = fs::remove_dir_all(&stage_root);
            return Err(format!("link_stage:{}: {error}", path.display()));
        }
        self.roots.push(stage_root.clone());
        let mut count = 0;
        let mut empty_dirs = Vec::new();
        if let Err(error) = copy_tree(&root, &path, &path, 0, &mut count, &mut empty_dirs) {
            let _ = fs::remove_dir_all(&stage_root);
            self.roots.pop();
            return Err(error);
        }
        let staged = crate::cli::pkg_tree::hash_bundle_package(&path)?;
        if bundle_before != staged {
            let _ = fs::remove_dir_all(&stage_root);
            self.roots.pop();
            return Err(if expected_sha.is_some() {
                "sha_mismatch".into()
            } else {
                "link_bundle_changed".into()
            });
        }
        Ok((path, staged, empty_dirs))
    }

    pub(super) fn compile_sources(
        &self,
        root: &Path,
        sources: &[String],
        include_dirs: &[String],
        opt: &str,
        debug: bool,
    ) -> Result<Vec<String>, String> {
        if sources.is_empty() {
            return Ok(Vec::new());
        }
        let root = root.to_str().ok_or("link_bad_bundle_path")?;
        let stage_root = Path::new(root).parent().ok_or("link_bad_bundle_path")?;
        let object_dir = stage_root.join("objects");
        create_stage_dir(&object_dir)
            .map_err(|error| format!("link_stage:{}: {error}", object_dir.display()))?;
        let opt_flag = format!("-O{opt}");
        let prefix_map = format!("-ffile-prefix-map={root}=.");
        let debug_map = format!("-fdebug-prefix-map={root}=.");
        let mut objects = Vec::with_capacity(sources.len());
        for (index, source) in sources.iter().enumerate() {
            let object = object_dir.join(format!("qq-bundle-{index}.o"));
            let mut args = vec![
                "-std=c11".to_owned(),
                opt_flag.clone(),
                "-fno-strict-aliasing".to_owned(),
                "-ffp-contract=off".to_owned(),
                prefix_map.clone(),
            ];
            if debug {
                args.extend([
                    "-g".to_owned(),
                    "-fdebug-compilation-dir=.".to_owned(),
                    debug_map.clone(),
                ]);
            }
            #[cfg(target_os = "windows")]
            args.push("-mno-incremental-linker-compatible".to_owned());
            #[cfg(target_os = "linux")]
            args.push("-pthread".to_owned());
            for dir in include_dirs {
                args.push("-I".to_owned());
                args.push(dir.clone());
            }
            args.extend(["-c".to_owned(), source.clone(), "-o".to_owned()]);
            args.push(object.to_str().ok_or("link_bad_bundle_path")?.to_owned());
            let arg_refs = args.iter().map(String::as_str).collect::<Vec<_>>();
            let (success, _, stderr) = crate::backend::run_cmd_with_stdin_in_temp_dir(
                "clang",
                &arg_refs,
                &[],
                &object_dir,
            )
            .map_err(|error| format!("link_bundle_compiler:{error}"))?;
            if !success {
                let stderr = String::from_utf8_lossy(&stderr).replace(root, "<package>");
                return Err(format!("link_bundle_compile:{source}: {stderr}"));
            }
            objects.push(object.to_str().ok_or("link_bad_bundle_path")?.to_owned());
        }
        Ok(objects)
    }
}

fn copy_tree(
    src: &Path,
    dst: &Path,
    root: &Path,
    depth: usize,
    count: &mut usize,
    empty_dirs: &mut Vec<PathBuf>,
) -> Result<(), String> {
    if depth > MAX_DEPTH {
        return Err("link_path_too_deep".into());
    }
    let at_root = depth == 0;
    for entry in fs::read_dir(src).map_err(|e| format!("link_readdir:{}: {e}", src.display()))? {
        let entry = entry.map_err(|e| format!("link_readdir:{}: {e}", src.display()))?;
        let name = entry
            .file_name()
            .into_string()
            .map_err(|_| "link_bad_filename".to_string())?;
        if at_root && crate::cli::pkg_tree::sensitive(&name) {
            continue;
        }
        let from = entry.path();
        let to = dst.join(&name);
        let kind = fs::symlink_metadata(&from).map_err(|e| format!("link_stat:{name}: {e}"))?;
        if crate::cli::pkg_tree::sensitive(&name) && !at_root {
            return Err("link_sensitive_input".into());
        }
        let ignored = matches!(name.as_str(), ".git" | "target" | ".DS_Store" | "qq.lock");
        if ignored {
            if kind.file_type().is_symlink() {
                return Err(format!("symlink:{}", from.display()));
            }
            if at_root {
                continue;
            }
            return Err(format!("link_unhashed_input:{}", from.display()));
        }
        *count += 1;
        if *count > MAX_INPUTS {
            return Err("link_input_limit".into());
        }
        if kind.file_type().is_symlink() {
            return Err(format!("symlink:{}", from.display()));
        }
        if kind.is_dir() {
            fs::create_dir(&to).map_err(|e| format!("link_mkdir:{}: {e}", to.display()))?;
            let before = *count;
            copy_tree(&from, &to, root, depth + 1, count, empty_dirs)?;
            if *count == before {
                empty_dirs.push(to.strip_prefix(root).map_err(|_| "link_bad_bundle_path")?.into());
            }
        } else if kind.is_file() {
            fs::copy(&from, &to).map_err(|e| format!("link_copy:{}: {e}", from.display()))?;
        } else {
            return Err(format!("non_regular:{}", from.display()));
        }
    }
    Ok(())
}

fn checked_path(root: &Path, path: &str, is_dir: bool) -> Result<String, String> {
    if !valid_bundle_path(path, is_dir) {
        let field = if is_dir { "include_dirs" } else { "c_sources" };
        return Err(format!("link_bad_{field}:{path}"));
    }
    let target = if path == "." {
        root.to_path_buf()
    } else {
        root.join(path)
    };
    let meta = fs::symlink_metadata(&target).map_err(|_| format!("missing:{path}"))?;
    if meta.file_type().is_symlink() {
        return Err(format!("symlink:{}", target.display()));
    }
    if is_dir && !meta.is_dir() {
        return Err(format!("not_dir:{path}"));
    }
    if !is_dir && !meta.is_file() {
        return Err(format!("non_regular:{}", target.display()));
    }
    target
        .to_str()
        .map(str::to_owned)
        .ok_or_else(|| "link_bad_bundle_path".into())
}

pub(super) fn stage_bundles(
    dir: &Path,
    package_roots: &[PathBuf],
    spec: &mut Spec,
    stage: &mut BundleStage,
    expected_sha: Option<&str>,
) -> Result<(), String> {
    if spec.c_sources.is_empty() && spec.include_dirs.is_empty() {
        return Ok(());
    }
    let source = fs::canonicalize(dir).map_err(|_| format!("missing:{}", dir.display()))?;
    // All live aliases with the same declarations use one snapshot for this build.
    if expected_sha.is_none() && !stage.first(BundleOrigin::Live(source.clone()), spec) {
        return Ok(());
    }
    let (root, digest, mut empty_dirs) = stage.create(source, package_roots, expected_sha)?;
    if let Some(pin) = expected_sha {
        // Check every pinned copy. File hashes alone omit empty directory layouts.
        empty_dirs.sort_unstable();
        let origin = BundleOrigin::Pinned { pin: pin.into(), digest, empty_dirs };
        if !stage.first(origin, spec) {
            return Ok(());
        }
    }
    for path in &mut spec.c_sources {
        *path = checked_path(&root, path, false)?;
    }
    for path in &mut spec.include_dirs {
        *path = checked_path(&root, path, true)?;
    }
    spec.bundle_root = Some(root.to_str().ok_or("link_bad_bundle_path")?.to_owned());
    Ok(())
}

#[cfg(test)]
#[path = "bundles/tests.rs"]
mod tests;
