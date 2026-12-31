//! Compare a mounted manifest with its own lock row, without fetching any children.
use super::pkg_tree::directory;
use super::{Dependencies, LookupError, Manifest, Origin, Pin, child_deps, metadata, requirement, source_matches};
use std::collections::{BTreeMap, BTreeSet, VecDeque};
use std::path::{Component, Path, PathBuf};

fn check_requirement(pins: &BTreeMap<String, Pin>, name: &str, req: &str) -> Result<(), String> {
    let pin = pins.get(name).ok_or_else(|| format!("lock_missing_dep:{name}"))?;
    if !pin.source.starts_with("registry:") || !requirement::satisfies(&pin.version, req) {
        return Err(format!("lock_mvs_conflict:{name}"));
    }
    Ok(())
}

// Check references only after collecting the complete lock in name order.
pub(super) fn check_index(pins: &BTreeMap<String, Pin>) -> Result<(), String> {
    for row in pins.values() {
        let Some(edges) = &row.index_deps else { continue };
        if !row.source.starts_with("registry:") || row.deps.is_empty() { return Err("lock_bad_index_deps".into()); }
        for edge in edges {
            let (name, req) = edge.split_once('@').ok_or("lock_bad_index_deps")?;
            if !row.deps.contains(name) || !requirement::valid(req) { return Err("lock_bad_index_deps".into()); }
            check_requirement(pins, name, req)?;
        }
    }
    Ok(())
}

// A lock-only checkout can be absent. Compare its recorded path relative to
// the project with the dependency path relative to its declaring package.
fn normalized(path: &Path) -> PathBuf {
    let mut out = PathBuf::new();
    for part in path.components() {
        match part {
            Component::CurDir => {}
            Component::ParentDir if out.file_name().is_some() => { out.pop(); }
            Component::ParentDir if out.has_root() => {}
            _ => out.push(part),
        }
    }
    out
}

pub(super) fn same_live_dir(a: &Path, b: &Path) -> bool {
    a.canonicalize().is_ok_and(|a| b.canonicalize().is_ok_and(|b| a == b))
}

fn resolve_with_missing_tail(path: &Path) -> Option<PathBuf> {
    for base in path.ancestors() {
        let Ok(real) = base.canonicalize() else {
            // Only skip absent components. An unresolved link can point outside this path.
            if directory(base) != Ok(false) { return None; }
            continue;
        };
        let tail = path.strip_prefix(base).ok()?;
        // An existing file cannot supply a missing directory, even before "..".
        if !tail.as_os_str().is_empty() && !real.is_dir() { return None; }
        return Some(normalized(&real.join(tail)));
    }
    None
}

pub(super) fn same_recorded_path(expected: &Path, locked: &Path) -> bool {
    let Some(a) = resolve_with_missing_tail(expected) else { return false; };
    resolve_with_missing_tail(locked).is_some_and(|b| a == b)
}

// Compare two real checkouts or two absent checkouts with matching recorded paths.
pub(super) fn same_checkout(a: &Path, b: &Path) -> bool {
    match (directory(a), directory(b)) {
        (Ok(true), Ok(true)) => same_live_dir(a, b),
        (Ok(false), Ok(false)) => same_recorded_path(a, b),
        _ => false,
    }
}

fn child_path(root: &Path, parent: &str, relative: &str, source: &str, live: bool) -> Result<bool, String> {
    let parent = parent.strip_prefix("path:").ok_or("remote_path")?;
    let Some(pin) = source.strip_prefix("path:") else { return Ok(false) };
    let expected = root.join(parent).join(relative);
    let locked = root.join(pin);
    if live { return Ok(same_checkout(&expected, &locked)); }
    // A vendored manifest can retain an alias that the lock recorded canonically.
    Ok(normalized(&expected) == normalized(&locked) || same_recorded_path(&expected, &locked))
}

fn check_manifest(
    root: &Path, pins: &BTreeMap<String, Pin>, parent: &Pin, deps: &Dependencies, live: bool,
) -> Result<(), String> {
    let mismatch = || format!("lock_deps_mismatch:{}", parent.name);
    for (name, spec) in deps {
        if !parent.deps.contains(name) { return Err(mismatch()); }
        if let Some(req) = spec.strip_prefix("registry:") {
            check_requirement(pins, name, req)?;
            continue;
        }
        let pin = pins.get(name).ok_or_else(|| format!("lock_missing_dep:{name}"))?;
        let matches = if let Some(path) = spec.strip_prefix("path:") {
            child_path(root, &parent.source, path, &pin.source, live)?
        } else {
            source_matches(root, root, name, spec, &pin.source)
        };
        if !matches { return Err(format!("drift:{name}")); }
    }
    if deps.len() == parent.deps.len() { return Ok(()); }
    if !parent.source.starts_with("registry:") { return Err(mismatch()); }
    // Pre-range registry locks retained only the names of index-only children.
    let index = parent.index_deps.as_ref().map(|edges| edges.iter()
        .filter_map(|edge| edge.split_once('@').map(|(name, _)| name)).collect::<BTreeSet<_>>());
    for name in parent.deps.iter().filter(|n| !deps.contains_key(*n)) {
        if let Some(names) = &index {
            if !names.contains(name.as_str()) { return Err(mismatch()); }
        } else {
            let child = pins.get(name).ok_or_else(|| format!("lock_missing_dep:{name}"))?;
            if !child.source.starts_with("registry:") { return Err(format!("drift:{name}")); }
        }
    }
    Ok(())
}

pub(super) enum Route { Live, Recorded }

// A missing checkout leaves its recorded descendants available offline.
pub(super) fn route(root: &Path, pins: &BTreeMap<String, Pin>, pin: &Pin) -> Result<Route, String> {
    let path = root.join(pin.source.strip_prefix("path:").ok_or("remote_path")?);
    if !directory(&path)? { return Ok(Route::Recorded); }
    let doc = metadata(&path.join("qq.toml"))?.unwrap_or_default();
    check_manifest(root, pins, pin, &child_deps(&doc)?, true)?;
    Ok(Route::Live)
}

// A reverse index lets each import visit only its candidate ancestors.
pub(super) struct Parents(BTreeMap<String, Vec<String>>);

impl Parents {
    pub(super) fn new<'a>(pins: &BTreeMap<String, Pin>, names: impl Iterator<Item = &'a String>) -> Self {
        let mut parents: BTreeMap<String, Vec<String>> = BTreeMap::new();
        for name in names {
            let Some(pin) = pins.get(name) else { continue };
            for child in &pin.deps {
                parents.entry(child.clone()).or_default().push(name.clone());
            }
        }
        Self(parents)
    }

    pub(super) fn relevant<'a>(&'a self, target: &'a str) -> BTreeSet<&'a str> {
        let mut need = BTreeSet::from([target]);
        let mut pending = vec![target];
        while let Some(name) = pending.pop() {
            if let Some(parents) = self.0.get(name) {
                pending.extend(parents.iter().map(String::as_str).filter(|p| need.insert(p)));
            }
        }
        need
    }
}

// The lock describes reachability without requiring any checkout to exist.
// First discovery in breadth-first name order selects one shortest path.
#[derive(Clone, Default)]
pub(super) struct LivePaths {
    parents: BTreeMap<String, Option<String>>,
}

impl LivePaths {
    pub(super) fn new(deps: &Dependencies, pins: &BTreeMap<String, Pin>) -> Self {
        let mut paths = Self::default();
        let mut pending = VecDeque::new();
        let local = |name: &str| pins.get(name).filter(|p| p.source.starts_with("path:"));
        for (name, spec) in deps {
            if spec.starts_with("path:") && let Some(pin) = local(name) {
                paths.parents.insert(name.clone(), None);
                pending.push_back(pin);
            }
        }
        while let Some(pin) = pending.pop_front() {
            for child in &pin.deps {
                if !paths.parents.contains_key(child) && let Some(next) = local(child) {
                    paths.parents.insert(child.clone(), Some(pin.name.clone()));
                    pending.push_back(next);
                }
            }
        }
        paths
    }

    fn select(&self, mf: &Manifest, pin: &Pin) -> Result<Origin, String> {
        if let Some(spec) = mf.deps.get(&pin.name) {
            // Tests must satisfy every constraint, including a regular and
            // a dev declaration for the same name in the importing member.
            let dev = mf.dev_deps.get(&pin.name).filter(|d| mf.include_dev && *d != spec);
            for req in std::iter::once(spec).chain(dev) {
                if !source_matches(&mf.root, &mf.lock_root, &pin.name, req, &pin.source) {
                    return Err(format!("drift:{}", pin.name));
                }
            }
            if let Some(path) = spec.strip_prefix("path:") { return Origin::local(&mf.root.join(path)); }
        }
        if self.parents.contains_key(&pin.name) && let Some(path) = pin.source.strip_prefix("path:") {
            return Origin::local(&mf.lock_root.join(path));
        }
        Origin::snapshot(&mf.lock_root, &pin.name, &pin.sha)
    }

    // A descendant can be imported before its parents. Read only their manifests.
    fn check_chain(&mut self, mf: &Manifest, pins: &BTreeMap<String, Pin>, pin: &Pin) -> Result<(), String> {
        let mut chain = Vec::new();
        let mut row = pin;
        while let Some(Some(parent)) = self.parents.get(&row.name) {
            row = &pins[parent];
            chain.push(row);
        }
        for ancestor in chain.into_iter().rev() {
            let Origin::Local(dir) = self.select(mf, ancestor)? else { unreachable!() };
            let doc = metadata(&dir.join("qq.toml"))?.unwrap_or_default();
            self.check(&mf.lock_root, pins, ancestor, &child_deps(&doc)?)?;
        }
        Ok(())
    }

    pub(super) fn origin(&mut self, mf: &Manifest, pins: &BTreeMap<String, Pin>, pin: &Pin) -> Result<Origin, String> {
        self.check_chain(mf, pins, pin)?;
        self.select(mf, pin)
    }

    pub(super) fn import_origin(&mut self, mf: &Manifest, pins: &BTreeMap<String, Pin>, pin: &Pin, imports: &[(&str, String)]) -> Result<Origin, LookupError> {
        if let Err(message) = self.check_chain(mf, pins, pin) {
            if imports.is_empty() || !self.parents.get(&pin.name).is_some_and(Option::is_some)
                || !self.has_alternate(mf, pins, &pin.name, imports)
            {
                return Err(LookupError { message, ancestor: true });
            }
            *self.parents.get_mut(&pin.name).unwrap() = None;
        }
        self.select(mf, pin).map_err(Into::into)
    }

    pub(super) fn confirm_children(&self, pin: &Pin, confirmed: &mut BTreeSet<String>) {
        for name in &pin.deps {
            if self.parents.contains_key(name) { confirmed.insert(name.clone()); }
        }
    }


    // Restrict reads to local ancestors of the failed pin. Walk each candidate
    // once and let a complete, verified chain authorize the requested pin.
    fn has_alternate(&self, mf: &Manifest, pins: &BTreeMap<String, Pin>, target: &str, imports: &[(&str, String)]) -> bool {
        let graph = Parents::new(pins, self.parents.keys());
        let mut need = graph.relevant(target);
        let mut pending = Vec::new();
        let mut seeds = BTreeMap::<&str, Vec<&str>>::new();
        for (name, rest) in imports.iter().filter(|(name, _)| need.contains(name)) {
            seeds.entry(name).or_default().push(rest);
        }
        let mut verified = BTreeSet::new();
        for (name, selectors) in seeds {
            let pin = &pins[name];
            let tree = self.select(mf, pin).and_then(|origin| origin.load());
            if let Ok(tree) = tree
                && selectors.into_iter().any(|r| tree.imported_path(name, r).is_ok_and(|p| p.is_some()))
                && check_manifest(&mf.lock_root, pins, pin, &tree.deps, true).is_ok()
            {
                verified.insert(name);
                need.remove(name);
                pending.push(name);
            }
        }
        while let Some(name) = pending.pop() {
            let pin = &pins[name];
            if !verified.contains(name) && self.check_live_layout(mf, pins, pin).is_err() { continue; }
            for child in &pin.deps {
                if child == target { return true; }
                if need.remove(child.as_str()) { pending.push(child); }
            }
        }
        false
    }

    fn check_live_layout(&self, mf: &Manifest, pins: &BTreeMap<String, Pin>, pin: &Pin) -> Result<(), String> {
        let (dir, doc) = self.select(mf, pin)?.link_manifest()?;
        check_manifest(&mf.lock_root, pins, pin, &child_deps(&doc)?, true)?;
        super::pkg_tree::local_src_root(&dir, &doc)?;
        Ok(())
    }

    pub(super) fn check(&mut self, lock: &Path, pins: &BTreeMap<String, Pin>, pin: &Pin, deps: &Dependencies) -> Result<(), String> {
        let live = self.parents.contains_key(&pin.name);
        check_manifest(lock, pins, pin, deps, live)?;
        // A verified parent supplies a path to each live child. A different
        // unused parent of the same child need not be present on disk.
        if live {
            for child in &pin.deps {
                if let Some(via) = self.parents.get_mut(child) { *via = None; }
            }
        }
        Ok(())
    }
}
