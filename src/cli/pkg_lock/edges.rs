//! Compare a mounted manifest with its own lock row, without fetching any children.
use super::pkg_tree::{covered_checkout, directory, normalized};
use super::{Dependencies, LookupError, Manifest, Origin, Pin, child_deps, requirement, source_matches};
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

pub(super) fn same_live_dir(a: &Path, b: &Path) -> bool {
    a.canonicalize().is_ok_and(|a| b.canonicalize().is_ok_and(|b| a == b))
}

enum Tail { Recorded, Missing, Reentry, Ancestry }

fn resolve_with_missing_tail(path: &Path, mode: Tail) -> Option<PathBuf> {
    for base in path.ancestors() {
        // Some systems canonicalize "file/.." even though the original path is not traversable.
        let Ok(info) = base.metadata() else {
            // Only skip absent components. An unresolved link can point outside this path.
            if directory(base) != Ok(false) { return None; }
            continue;
        };
        let real = base.canonicalize().ok()?;
        let tail = path.strip_prefix(base).ok()?;
        if tail.as_os_str().is_empty() {
            return (!matches!(mode, Tail::Missing | Tail::Ancestry)).then_some(real);
        }
        // Only the filesystem can resolve an outside detour through "..".
        if matches!(mode, Tail::Reentry) && tail.components().any(|c| c == Component::ParentDir) { return None; }
        // Confirm the first missing component without a trailing slash.
        let Some(Component::Normal(first)) = tail.components().next() else { return None; };
        if !info.is_dir() || directory(&real.join(first)) != Ok(false) { return None; }
        // Keep unresolved .. components when comparing two declared checkout prefixes.
        let joined = real.join(tail);
        return Some(if matches!(mode, Tail::Ancestry) { joined } else { normalized(&joined) });
    }
    None
}

pub(super) fn same_recorded_path(expected: &Path, locked: &Path) -> bool {
    let Some(a) = resolve_with_missing_tail(expected, Tail::Recorded) else { return false; };
    resolve_with_missing_tail(locked, Tail::Recorded).is_some_and(|b| a == b)
}

// A missing detour before ".." cannot turn a present checkout into an absent one.
fn confirmed_missing(path: &Path) -> Option<PathBuf> {
    missing_paths(path).map(|(loc, _)| loc)
}

pub(super) fn missing_paths(path: &Path) -> Option<(PathBuf, PathBuf)> {
    let key = resolve_with_missing_tail(path, Tail::Ancestry)?;
    let loc = normalized(&key);
    if loc.as_os_str() != path.as_os_str() && resolve_with_missing_tail(&loc, Tail::Missing).as_ref() != Some(&loc) {
        return None;
    }
    Some((loc, key))
}

// Compare two real checkouts or two absent checkouts with matching recorded paths.
pub(super) fn same_checkout(a: &Path, b: &Path) -> bool {
    match (directory(a), directory(b)) {
        (Ok(true), Ok(true)) => same_live_dir(a, b),
        (Ok(false), Ok(false)) => confirmed_missing(a).is_some_and(|loc| {
            a.as_os_str() == b.as_os_str() || confirmed_missing(b).is_some_and(|other| loc == other)
        }),
        _ => false,
    }
}

fn split_child(path: &str) -> (&str, Option<&str>) {
    path.split_once(std::path::is_separator)
        .map_or((path, None), |(part, rest)| (part, Some(rest)))
}

// Only mount the snapshot again at the same checkout under its recorded parent.
fn snapshot_resume<'a>(base: &Path, tail: &'a str, checkout: &Path) -> Option<&'a str> {
    let name = checkout.file_name()?;
    let parent = checkout.parent()?;
    let mut suffix = tail;
    loop {
        let (part, rest) = split_child(suffix);
        if std::ffi::OsStr::new(part) == name {
            let offset = tail.len() - suffix.len();
            if (offset == 0 && base == parent)
                || resolve_with_missing_tail(&base.join(&tail[..offset]), Tail::Reentry).as_deref() == Some(parent)
            {
                return Some(rest.unwrap_or(""));
            }
        }
        suffix = rest?;
    }
}

// A plain sibling needs no snapshot. Look for a directory crossed on the way
// back out of a missing ancestor, including reentry through a live alias.
fn ancestor_detour(checkout: &Path, relative: &str) -> bool {
    let mut parts = Path::new(relative).components();
    let mut base = checkout;
    let mut depth = 0;
    loop {
        let tail = parts.as_path();
        match parts.next() {
            Some(Component::CurDir) => {}
            Some(Component::ParentDir) if depth > 0 => depth -= 1,
            Some(Component::ParentDir) => base = base.parent().unwrap_or(base),
            Some(Component::Normal(_)) if base == checkout => depth += 1,
            Some(Component::Normal(_)) => {
                if !parts.any(|c| c == Component::ParentDir) { return false; }
                if directory(base) == Ok(false) { return true; }
                let Some(tail) = tail.to_str() else { return false };
                return checkout.ancestors().skip(1).take_while(|p| directory(p) == Ok(false))
                    .any(|p| snapshot_resume(base, tail, p).is_some_and(|s| {
                        Path::new(s).components().any(|c| c == Component::ParentDir)
                    }));
            }
            _ => return false,
        }
    }
}

pub(super) struct Cover {
    pub checkout: PathBuf,
    pub snapshot: PathBuf,
}

// Two direct dependencies can share a checkout without a dependency edge.
// An unresolved alias followed by .. cannot establish that relationship.
pub(super) fn enclosing_snapshot<T>(
    root: &Path, pins: &BTreeMap<String, Pin>, parent: &Pin, checkout: &Path, mut sources: Option<super::SourceCovers<'_>>,
    accept: impl Fn(Cover) -> Option<T>,
) -> Option<T> {
    let declared = root.join(parent.source.strip_prefix("path:")?);
    let nested = resolve_with_missing_tail(&declared, Tail::Ancestry)?;
    let detour = nested != checkout;
    let enclosed = checkout.parent().is_some_and(|p| directory(p) == Ok(false));
    let live = sources.as_ref().map(|s| s.live);
    let mut candidates = pins.iter().filter_map(|(name, pin)| {
        if name == &parent.name { return None; }
        let relative = pin.source.strip_prefix("path:")?;
        let alias = live.is_some() && (detour || name < &parent.name) && pin.sha == parent.sha;
        if (!alias && !enclosed) || live.is_some_and(|s| !s.parents.contains_key(name)) { return None; }
        let path = root.join(relative);
        let (base, key) = missing_paths(&path)?;
        let suffix = checkout.strip_prefix(&base).ok()?;
        let same = suffix.as_os_str().is_empty();
        if same && (!alias || key == nested && name > &parent.name) { return None; }
        let witness = live.is_some() && !covered_checkout(&key, &nested);
        if witness && (same || pin.deps.is_empty()) { return None; }
        let verify = if live.is_some() { !same } else { key.join(suffix) != nested };
        Some((verify, base, pin, key.components().count(), witness))
    });
    let select = |(verify, base, pin, _, witness): (bool, PathBuf, &Pin, usize, bool)| {
        let vendor = Origin::vendor(root, &pin.name, &pin.sha, None).ok()??;
        let snapshot = if let Some(dir) = sources.as_ref().and_then(|s| s.checked.get(&pin.name)) {
            dir.clone()
        } else {
            let (dir, _) = vendor.link_manifest().ok()?;
            if let Some(s) = &mut sources { s.checked.insert(pin.name.clone(), dir.clone()); }
            dir
        };
        if verify {
            let suffix = checkout.strip_prefix(&base).ok()?;
            if witness && !super::declares_nested(root, pins, pin, &base, &snapshot, &nested, sources.as_mut()?.interiors) {
                return None;
            }
            if !super::pkg_tree::nested_pin(&snapshot, suffix, &parent.sha) { return None; }
        }
        accept(Cover { checkout: base, snapshot })
    };
    if !enclosed && !detour { return candidates.find_map(select); }
    // Prefer the outermost checkout and its shortest proven spelling, then lock order.
    let mut ranked: Vec<_> = candidates.collect();
    ranked.sort_by_key(|(verify, base, _, len, _)| (base.as_os_str().len(), *verify, *len));
    ranked.into_iter().find_map(select)
}

// Prefer the current package until the path climbs into its verified outer checkout.
fn missing_checkout_child(checkout: &Path, snapshot: &Path, relative: &str, cover: Option<&Cover>) -> Option<PathBuf> {
    let anchored = |p: &str| matches!(Path::new(p).components().next(),
        Some(Component::Prefix(_) | Component::RootDir));
    if anchored(relative) { return Some(checkout.join(relative)); }
    let (outer, tree) = cover.map_or((checkout, snapshot), |c| (c.checkout.as_path(), c.snapshot.as_path()));
    let mut base = checkout.to_path_buf();
    let mut probe = snapshot.to_path_buf();
    let mut tail = relative;
    loop {
        let (part, rest) = split_child(tail);
        match part {
            "" | "." => {}
            ".." => {
                base.pop();
                if probe == tree {
                    probe.clear();
                } else if probe == snapshot {
                    probe = tree.to_path_buf();
                    for part in base.strip_prefix(outer).ok()? {
                        probe.push(part);
                        directory(&probe).ok()?;
                    }
                } else {
                    probe.pop();
                }
            }
            _ => {
                if cfg!(windows) && anchored(part) { return None; }
                if probe.as_os_str().is_empty() {
                    let Some(suffix) = snapshot_resume(&base, tail, outer) else {
                        return Some(base.join(tail));
                    };
                    base = outer.to_path_buf();
                    probe = tree.to_path_buf();
                    tail = suffix;
                    continue;
                }
                base.push(part);
                if base == checkout { probe = snapshot.to_path_buf(); } else { probe.push(part); }
                // Empty directories can be omitted from a copy of the vendor files.
                directory(&probe).ok()?;
            }
        }
        let Some(rest) = rest else { return Some(base); };
        tail = rest;
    }
}

fn child_path(
    root: &Path, parent: &str, relative: &str, source: &str, origin: &Origin, cover: Option<&Cover>,
) -> Result<bool, String> {
    let parent = parent.strip_prefix("path:").ok_or("remote_path")?;
    let Some(pin) = source.strip_prefix("path:") else { return Ok(false) };
    let locked = root.join(pin);
    if let Some((base, snapshot)) = origin.declared_checkout() {
        let expected = match snapshot {
            Some(dir) => missing_checkout_child(base, dir, relative, cover),
            None => Some(base.join(relative)),
        };
        return Ok(expected.is_some_and(|path| same_checkout(&path, &locked)));
    }
    // A vendored manifest can retain an alias that the lock recorded canonically.
    let expected = root.join(parent).join(relative);
    Ok(normalized(&expected) == normalized(&locked) || same_recorded_path(&expected, &locked))
}

fn check_manifest(
    root: &Path, pins: &BTreeMap<String, Pin>, parent: &Pin, deps: &Dependencies, origin: &Origin,
) -> Result<(), String> {
    let mismatch = || format!("lock_deps_mismatch:{}", parent.name);
    let cover = origin.declared_checkout().and_then(|(checkout, snapshot)| {
        snapshot?;
        deps.values().filter_map(|s| s.strip_prefix("path:")).any(|r| ancestor_detour(checkout, r))
            .then(|| enclosing_snapshot(root, pins, parent, checkout, None, Some)).flatten()
    });
    for (name, spec) in deps {
        if !parent.deps.contains(name) { return Err(mismatch()); }
        if let Some(req) = spec.strip_prefix("registry:") {
            check_requirement(pins, name, req)?;
            continue;
        }
        let pin = pins.get(name).ok_or_else(|| format!("lock_missing_dep:{name}"))?;
        if spec.starts_with("git:file://") { return Err("git_file_denied".into()); }
        let matches = if let Some(path) = spec.strip_prefix("path:") {
            child_path(root, &parent.source, path, &pin.source, origin, cover.as_ref())?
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
    let Some(origin) = Origin::local(&path)? else { return Ok(Route::Recorded) };
    let (_, doc) = origin.link_manifest()?;
    check_manifest(root, pins, pin, &child_deps(&doc)?, &origin)?;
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

    fn checkout(mf: &Manifest, pin: &Pin, path: &Path) -> Result<Origin, String> {
        if let Some(origin) = Origin::local(path)? { return Ok(origin); }
        let missing = || format!("missing:{}", path.display());
        let checkout = confirmed_missing(path).ok_or_else(missing)?;
        Origin::vendor(&mf.lock_root, &pin.name, &pin.sha, Some(checkout))?.ok_or_else(missing)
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
            if let Some(path) = spec.strip_prefix("path:") { return Self::checkout(mf, pin, &mf.root.join(path)); }
        }
        if self.parents.contains_key(&pin.name) && let Some(path) = pin.source.strip_prefix("path:") {
            return Self::checkout(mf, pin, &mf.lock_root.join(path));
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
            let origin = self.select(mf, ancestor)?;
            let (_, doc) = origin.link_manifest()?;
            self.check(&mf.lock_root, pins, ancestor, &child_deps(&doc)?, &origin)?;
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
        if !self.parents.contains_key(&pin.name) { return; }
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
            let tree = self.select(mf, pin).and_then(|origin| {
                let tree = origin.load()?;
                check_manifest(&mf.lock_root, pins, pin, &tree.deps, &origin)?;
                Ok(tree)
            });
            if let Ok(tree) = tree
                && selectors.into_iter().any(|r| tree.imported_path(name, r).is_ok_and(|p| p.is_some()))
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
        let origin = self.select(mf, pin)?;
        let (dir, doc) = origin.link_manifest()?;
        check_manifest(&mf.lock_root, pins, pin, &child_deps(&doc)?, &origin)?;
        super::pkg_tree::local_src_root(&dir, &doc)?;
        Ok(())
    }

    pub(super) fn check(
        &mut self, lock: &Path, pins: &BTreeMap<String, Pin>, pin: &Pin, deps: &Dependencies, origin: &Origin,
    ) -> Result<(), String> {
        check_manifest(lock, pins, pin, deps, origin)?;
        // A verified parent supplies a path to each live child. A different
        // unused parent of the same child need not be present on disk.
        if origin.declared_checkout().is_some() {
            for child in &pin.deps {
                if let Some(via) = self.parents.get_mut(child) { *via = None; }
            }
        }
        Ok(())
    }
}
