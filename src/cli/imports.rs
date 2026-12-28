//! Select explicit imports and implicit peers within the importing module's search scope.
use super::pkg_lock::{LookupError, Packages, Source};
use super::project::{Manifest, is_safe_rel_import, safe_join_file_cached};
use crate::ast::{Decl, ImportItems, Module};
use crate::span::DiagBag;
use std::collections::{BTreeSet, HashMap, HashSet, VecDeque};
use std::fs;
use std::path::{Path, PathBuf};

pub(super) struct Search<'a> {
    roots: Vec<PathBuf>,
    pub sdk: Option<PathBuf>,
    manifest: Option<&'a Manifest>,
    dirs: Vec<PathBuf>,
    live_imports: Vec<(&'a str, String)>,
    pub packages: Packages,
    pub canons: HashMap<PathBuf, PathBuf>,
    names: HashMap<PathBuf, HashSet<String>>,
    pub labels: Labels,
}

impl<'a> Search<'a> {
    pub fn new(files: &[PathBuf], manifest: Option<&'a Manifest>, std: Option<&Path>) -> Self {
        let mut dirs = Vec::new();
        let mut roots: Vec<_> = manifest.and_then(|m| m.root.canonicalize().ok()).into_iter().collect();
        let mut canons = HashMap::new();
        let mut push = |d: &Path, explicit: bool| {
            let d = if d.as_os_str().is_empty() { Path::new(".") } else { d };
            if dirs.iter().any(|p| p == d) { return; }
            dirs.push(d.to_owned());
            // Explicit files outside the first project can import their own peers.
            if explicit && files.len() > 1 && !roots.is_empty() && let Ok(dir) = d.canonicalize() {
                if !roots.iter().any(|r| dir.starts_with(r)) { roots.push(dir.clone()); }
                canons.insert(d.to_owned(), dir);
            }
        };
        for p in files {
            if let Some(d) = p.parent() { push(d, true); }
        }
        if let Some(m) = manifest {
            if m.src_dir.is_dir() { push(&m.src_dir, false); }
            push(&m.root, false);
        }
        if let Some(dir) = std { push(dir, false); }
        Self {
            roots, canons,
            sdk: std.and_then(|s| s.canonicalize().ok()),
            manifest, dirs, packages: Packages::default(),
            names: HashMap::new(), live_imports: Vec::new(),
            labels: Labels::default(),
        }
    }

    fn pinned(&mut self, parent: Option<&str>, imp: &str, explicit: bool) -> Result<Option<Source>, LookupError> {
        let Some(mf) = self.manifest else { return Ok(None) };
        let imports = if parent.is_none() { self.live_imports.as_slice() } else { &[] };
        self.packages.resolve(mf, parent, imp, explicit, imports)
            .map_err(|e| {
                let detail = super::pkg_tree::describe_cache_error(e.message);
                LookupError { message: format!("qqc: package integrity error for '{imp}': {detail}"), ..e }
            })
    }

    fn retry_pin(&mut self, imp: &str, confirmed: &BTreeSet<String>) -> Option<Source> {
        let name = imp.split_once('/').map_or(imp, |(name, _)| name);
        if !confirmed.contains(name) { return None; }
        let source = self.packages.resolve(self.manifest?, None, imp, false, &[]).ok()??;
        (source.owner.as_deref() == Some(name)).then_some(source)
    }

    // Record the directly declared live packages named by this module.
    pub fn live_imports<'b>(&mut self, paths: impl Iterator<Item = &'b str>) {
        self.live_imports.clear();
        let Some(mf) = self.manifest else { return };
        if mf.deps.is_empty() { return; }
        self.live_imports.extend(paths.filter_map(|path| {
            let (name, rest) = path.split_once('/').unwrap_or((path, ""));
            if path.starts_with("std/") || (!rest.is_empty() && (path.ends_with('/') || path.ends_with("/."))) {
                return None;
            }
            let (name, spec) = mf.deps.get_key_value(name)?;
            (spec.starts_with("path:") && super::pkg_tree::relative(path).is_ok()).then(|| (name.as_str(), rest.to_owned()))
        }));
    }

    pub fn explicit(&mut self, imp: &str, cur: &Path, owner: Option<&str>, in_sdk: bool) -> Result<Option<Source>, LookupError> {
        let rel = super::pkg_tree::relative(imp).map_err(|_| format!("qqc: unsafe import path '{imp}'"))?;
        let clean = rel.as_ref();
        // A bare package name can select its entry with a trailing slash.
        // A submodule must still name a file after the final separator.
        if !in_sdk && imp.strip_suffix('/').is_some_and(super::pkg_lock::valid_name) {
            return self.pinned(owner, imp, true);
        }
        if clean.is_empty() || imp.ends_with('/') || imp.ends_with("/.") {
            return Err(format!("qqc: unsafe import path '{imp}'").into());
        }
        if !in_sdk && let Some(p) = self.pinned(owner, imp, true)? { return Ok(Some(p)); }
        let sdk_name = clean.strip_prefix("std/").filter(|_| imp.starts_with("std/"));
        if sdk_name.is_none() && let Some(name) = owner { return Ok(self.packages.peer(name, cur, clean)?); }
        let suffix = if clean.ends_with(".qq") { "" } else { ".qq" };
        let rel = format!("{clean}{suffix}");
        if owner.is_none() && (!in_sdk || sdk_name.is_none()) {
            let dirs = if in_sdk { self.sdk.as_slice() } else { &self.dirs };
            for base in std::iter::once(cur).chain(dirs.iter().map(PathBuf::as_path)) {
                if let Some(p) = safe_join_file_cached(base, &rel, &mut self.canons)? {
                    if !self.allowed(&p) { return Err(format!("import escapes root: '{imp}'").into()); }
                    return Ok(Some(self.labels.local(p, base, cur, &rel)));
                }
            }
        }
        if let (Some(sdk), Some(name)) = (&self.sdk, sdk_name) {
            return Ok(safe_join_file_cached(sdk, &format!("{name}{suffix}"), &mut self.canons)?.map(Source::local));
        }
        Ok(None)
    }

    fn allowed(&self, p: &Path) -> bool {
        self.sdk.as_ref().is_some_and(|sd| p.starts_with(sd))
            || self.roots.is_empty() || self.roots.iter().any(|root| p.starts_with(root))
    }

    pub fn peer(&mut self, stem: &str, cur: &Path, owner: Option<&str>, in_sdk: bool) -> Result<Option<Source>, LookupError> {
        if !is_safe_rel_import(stem) { return Ok(None); }
        if let Some(name) = owner
            && let Some(p) = self.packages.peer(name, cur, stem)?
        {
            return Ok(Some(p));
        }
        let rel = format!("{stem}.qq");
        let dirs = if in_sdk || owner.is_some() { self.sdk.as_slice() } else { &self.dirs };
        for base in owner.is_none().then_some(cur).into_iter().chain(dirs.iter().map(PathBuf::as_path)) {
            let names = if let Some(set) = self.names.get(base) {
                set
            } else {
                let mut set = HashSet::new();
                if let Ok(rd) = fs::read_dir(base) {
                    for ent in rd.flatten() {
                        if let Some(name) = ent.file_name().to_str().and_then(|s| s.strip_suffix(".qq")) {
                            set.insert(name.to_string());
                        }
                    }
                }
                self.names.entry(base.to_path_buf()).or_insert(set)
            };
            if names.contains(stem)
                && let Ok(Some(p)) = safe_join_file_cached(base, &rel, &mut self.canons)
                && self.allowed(&p)
            {
                return Ok(Some(self.labels.local(p, base, cur, &rel)));
            }
        }
        if in_sdk { return Ok(None); }
        self.pinned(owner, stem, false)
    }
}

enum Queued {
    Source(Source),
    Retry(String),
}

pub(super) enum Binding {
    Import(usize, usize),
    Package(usize, String),
}

impl Binding {
    pub fn apply(self, modules: &mut [crate::ast::Module], aliases: &mut Vec<crate::span::PackageAlias>, target: usize) {
        match self {
            Self::Import(from, slot) => modules[from].imports[slot].target = Some(target),
            Self::Package(from, name) => aliases.push(crate::span::PackageAlias { from, name, target }),
        }
    }
}

pub(super) struct ResolvedImport {
    pub source: Source,
    pub from: Option<Binding>,
    pub retried: bool,
}

#[derive(Default)]
pub(super) struct ImportQueue {
    sources: VecDeque<(Queued, Option<Binding>)>,
    // This is in lookup order and is a subsequence of the queue.
    failures: VecDeque<(String, usize)>,
    confirmed: BTreeSet<String>,
}

impl ImportQueue {
    pub fn with_capacity(n: usize) -> Self {
        Self { sources: VecDeque::with_capacity(n), ..Self::default() }
    }

    pub fn push(&mut self, source: Source, from: Option<Binding>) {
        self.sources.push_back((Queued::Source(source), from));
    }

    pub fn accept(&mut self, search: &Search<'_>, source: &Source) {
        if !self.failures.is_empty() {
            search.packages.confirm_source(source, &mut self.confirmed);
        }
    }

    pub fn defer(&mut self, selector: &str, from: Option<Binding>, error: String, diagnostics: usize) {
        self.sources.push_back((Queued::Retry(selector.to_owned()), from));
        self.failures.push_back((error, diagnostics));
    }

    pub fn next(&mut self, search: &mut Search<'_>) -> Option<Result<ResolvedImport, ()>> {
        let (queued, from) = self.sources.pop_front()?;
        match queued {
            Queued::Source(source) => Some(Ok(ResolvedImport { source, from, retried: false })),
            Queued::Retry(selector) => {
                let Some(source) = search.retry_pin(&selector, &self.confirmed) else { return Some(Err(())); };
                self.accept(search, &source);
                self.failures.pop_front();
                Some(Ok(ResolvedImport { source, from, retried: true }))
            }
        }
    }

    pub fn first_failure(&self, diags: &mut DiagBag, message: &mut String) {
        if let Some((original, prefix)) = self.failures.front() {
            diags.items.truncate(*prefix);
            message.clone_from(original);
        }
    }
}

pub(super) fn mod_name_of(path: &Path) -> String {
    path.file_stem()
        .and_then(|s| s.to_str())
        .unwrap_or("main")
        .to_string()
}

pub(super) fn mod_shadows_prelude(m: &Module, sym: &str) -> bool {
    m.decls.iter().any(|d| match d {
        Decl::Struct { name, .. } | Decl::Enum { name, .. } | Decl::Iface { name, .. }
        | Decl::Const { name, .. } | Decl::Global { name, .. } | Decl::ExternFn { name, .. }
        | Decl::ErrAlias { name, .. } => name == sym,
        Decl::Fn(f) => f.recv.is_none() && f.name == sym,
        Decl::Test { .. } => false,
    }) || m.imports.iter().any(|i| matches!(&i.items, ImportItems::List(ls) if ls.iter().any(|(n, _)| n == sym)))
}

pub(super) struct LabelPolicy {
    pub capture: bool,
    pub terminal_local: bool,
}

#[derive(Default)]
pub(super) struct Labels {
    pending: HashMap<PathBuf, PathBuf>,
    dir: Option<PathBuf>,
    cwd: Option<PathBuf>,
    pub local_std: Vec<usize>,
}

impl Labels {
    // Keep the first successful import spelling for diagnostics. A queued
    // literal root has priority even if an earlier root also imports it.
    pub fn source_name(&mut self, path: &Path, literal: bool, local_labels: bool, terminal: bool) -> String {
        self.dir = None;
        if !local_labels { return path.display().to_string(); }
        let label = self.pending.remove(path).filter(|name| {
            // Two valid imports can exceed the symlink limit when joined.
            if literal { return false; }
            if name.is_relative() && self.cwd.is_none() {
                // Canonical Windows paths usually have a verbatim prefix.
                if cfg!(windows) && terminal { self.cwd = fs::canonicalize(".").ok(); }
                if self.cwd.is_none() { self.cwd = std::env::current_dir().ok(); }
            }
            path == name || self.cwd.as_ref().and_then(|d| path.strip_prefix(d).ok()) == Some(name)
                || fs::canonicalize(name).is_ok_and(|p| p == path)
        });
        let name = label.as_deref().unwrap_or(path);
        self.dir = name.parent().map(Path::to_owned);
        #[cfg(windows)]
        if terminal && let Some(label) = label.as_deref() { return terminal_import_name(label); }
        name.display().to_string()
    }

    fn local(&mut self, path: PathBuf, base: &Path, cur: &Path, rel: &str) -> Source {
        if let Some(dir) = &self.dir && !self.pending.contains_key(&path) {
            let dir = if base == cur { dir } else { base };
            let label = dir.strip_prefix(".").unwrap_or(dir).join(rel);
            self.pending.insert(path.clone(), label);
        }
        Source::local(path)
    }
}

#[cfg(windows)]
fn terminal_import_name(path: &Path) -> String {
    use std::path::{Component, Prefix};
    // Verbatim and device paths have their own separator rules.
    if matches!(path.components().next(), Some(Component::Prefix(p))
        if !matches!(p.kind(), Prefix::Disk(_) | Prefix::UNC(..))) {
        return path.display().to_string();
    }
    path.to_string_lossy().replace('\\', "/")
}
