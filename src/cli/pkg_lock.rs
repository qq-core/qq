//! Read locked package inputs without fetching or updating a dependency.
mod edges;
mod manifest;
mod requirement;
mod scope;
mod source;
mod strings;
use manifest::parse_tables;
pub(super) use manifest::{build_name, child_deps, component, project_name, tables, value};
use strings::outside_strings;
pub(super) use strings::{fields, manifest_field, quoted_key_hint, quoted_tail, toml_fields};

use super::pkg_tree::{self, Origin, Tree};
use super::project::Manifest;
use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::io::{self, Read};
use std::path::{Path, PathBuf};

pub(super) const MAX_METADATA: u64 = 4 << 20;
pub(super) const MAX_PACKAGES: usize = 512;
const MAX_EDGES: usize = 4096;

pub(super) fn metadata(path: &Path) -> Result<Option<String>, String> {
    metadata_bytes(path, false)?.map(decode_metadata).transpose()
}

pub(super) fn metadata_bytes(path: &Path, skip_directory: bool) -> Result<Option<Vec<u8>>, String> {
    match fs::symlink_metadata(path) {
        Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
        Ok(m) if skip_directory && m.is_dir() => return Ok(None),
        Ok(m) if !m.is_file() => return Err(format!("not a regular file: {}", path.display())),
        Err(e) => return Err(e.to_string()),
        _ => {}
    }
    read_bytes(path).map(Some)
}

fn read_bytes(path: &Path) -> Result<Vec<u8>, String> {
    let mut bytes = Vec::new();
    fs::File::open(path).map_err(|e| e.to_string())?.take(MAX_METADATA + 1)
        .read_to_end(&mut bytes).map_err(|e| e.to_string())?;
    if bytes.len() as u64 > MAX_METADATA { return Err("resolve_limit_metadata".into()); }
    Ok(bytes)
}

fn decode_metadata(bytes: Vec<u8>) -> Result<String, String> {
    String::from_utf8(bytes).map_err(|_| "stream did not contain valid UTF-8".into())
}

pub(super) fn read_metadata(path: &Path) -> Result<String, String> {
    decode_metadata(read_bytes(path)?)
}

pub(super) fn valid_name(s: &str) -> bool {
    s.len() <= 64 && s.as_bytes().first().is_some_and(u8::is_ascii_lowercase)
        && s.bytes().all(|b| b.is_ascii_lowercase() || b.is_ascii_digit() || matches!(b, b'_' | b'-'))
}

pub(super) fn unquoted(s: &str, sep: u8) -> Option<usize> {
    outside_strings(s).find(|&(_, b)| b == sep).map(|(i, _)| i)
}

fn pair(line: &str) -> Result<Option<(Cow<'_, str>, &str)>, String> {
    if line.is_empty() { return Err("bad_manifest".into()); }
    let (key, rest) = manifest_field(line, true).ok_or("bad_escape")?;
    if key.contains('\0') { return Err("bad_escape".into()); }
    Ok(rest.trim_start().strip_prefix('=').map(|s| (key, s.trim())))
}

pub(super) fn scalar(raw: &str) -> Result<Cow<'_, str>, String> {
    let (v, tail) = manifest_field(raw, false).ok_or("bad_escape")?;
    if v.contains('\0') || !tail.trim().is_empty() { return Err("bad_escape".into()); }
    Ok(v)
}

pub(super) fn array(s: &str) -> Option<Vec<String>> {
    toml_array(s).filter(|values| values.iter().all(|v| !v.contains('\0')))
}

pub(super) fn toml_array(s: &str) -> Option<Vec<String>> {
    let mut t = s.strip_prefix('[')?.strip_suffix(']')?.trim();
    let mut values = Vec::new();
    while !t.is_empty() {
        if !t.starts_with(['"', '\'']) { return None; }
        let (item, rest) = manifest_field(t, false)?;
        values.push(item.into_owned());
        t = rest.trim_start();
        if !t.is_empty() { t = t.strip_prefix(',')?.trim_start(); }
    }
    Some(values)
}

type Dependencies = BTreeMap<String, String>;

fn drive_relative_path(path: &str) -> bool {
    let s = path.as_bytes();
    cfg!(windows) && s.len() >= 2 && s[0].is_ascii_alphabetic() && s[1] == b':'
        && !matches!(s.get(2), Some(b'/' | b'\\'))
}

fn version(s: &str) -> bool {
    let unpadded = |s: &str| !s.is_empty() && (s == "0" || !s.starts_with('0'));
    let ids = |s: &str, pre: bool| s.split('.').all(|part| {
        !part.is_empty() && part.bytes().all(|b| b.is_ascii_alphanumeric() || b == b'-')
            && (!pre || !part.bytes().all(|b| b.is_ascii_digit()) || unpadded(part))
    });
    let mut core = s.strip_prefix('v').unwrap_or(s);
    if let Some((left, build)) = core.split_once('+') {
        if !ids(build, false) { return false; }
        core = left;
    }
    if let Some((left, pre)) = core.split_once('-') {
        if !ids(pre, true) { return false; }
        core = left;
    }
    core.split('.').count() == 3 && core.split('.').all(|n| unpadded(n) && n.bytes().all(|b| b.is_ascii_digit()))
}

#[derive(Clone, Default)]
struct Pin {
    pub name: String,
    pub source: String,
    pub sha: String,
    pub deps: BTreeSet<String>,
    version: String,
    index_deps: Option<BTreeSet<String>>,
    commit: String,
}

fn registry_version<'a>(source: &'a str, name: &str) -> Option<&'a str> {
    let (base, frag) = source.strip_prefix("registry:")?.rsplit_once('#')?;
    if base.is_empty() { return None; }
    frag.strip_prefix(name)?.strip_prefix('@')
}

fn finish(mut row: Pin, pins: &mut BTreeMap<String, Pin>, edges: &mut usize) -> Result<(), String> {
    if !valid_name(&row.name) { return Err(format!("lock_bad_pkg:{}", row.name)); }
    if row.source.is_empty() { return Err(format!("lock_no_src:{}", row.name)); }
    if row.source.strip_prefix("path:").is_some_and(drive_relative_path) {
        return Err(format!("lock_bad_path:{}", row.name));
    }
    let lower_hex = |s: &str| s.bytes().all(|b| b.is_ascii_digit() || matches!(b, b'a'..=b'f'));
    if !row.commit.is_empty() {
        let oid = |s: &str| matches!(s.len(), 40 | 64) && lower_hex(s);
        if !row.source.starts_with("git:") || !oid(&row.commit) { return Err(format!("lock_bad_commit:{}", row.name)); }
        if let Some((_, rev)) = row.source.rsplit_once('#') && oid(rev) && rev != row.commit {
            return Err(format!("lock_commit_mismatch:{}", row.name));
        }
    }
    if row.sha.len() != 64 || !lower_hex(&row.sha) {
        return Err(format!("lock_bad_sha:{}", row.name));
    }
    if row.deps.iter().any(|s| !valid_name(s)) { return Err("lock_bad_dep".into()); }
    if row.source.starts_with("registry:") {
        let actual = registry_version(&row.source, &row.name).filter(|v| version(v))
            .ok_or_else(|| format!("lock_version_mismatch:{}", row.name))?;
        if row.version.is_empty() { row.version = actual.to_owned(); }
        if row.version != actual { return Err(format!("lock_version_mismatch:{}", row.name)); }
    }
    source::check(&row.source, &row.name)?;
    if pins.contains_key(&row.name) { return Err(format!("lock_dup_pkg:{}", row.name)); }
    if pins.len() >= MAX_PACKAGES { return Err("resolve_limit_packages".into()); }
    *edges += row.deps.len();
    if *edges > MAX_EDGES { return Err("resolve_limit_edges".into()); }
    pins.insert(row.name.clone(), row);
    Ok(())
}

// Check all pinned components. Missing pins are diagnosed when the edge is used.
fn check_cycles(pins: &BTreeMap<String, Pin>) -> Result<(), String> {
    let mut parents: BTreeMap<_, _> = pins.iter().map(|(name, pin)| (name, (pin, 0usize))).collect();
    for child in pins.values().flat_map(|pin| &pin.deps) {
        if let Some((_, n)) = parents.get_mut(child) { *n += 1; }
    }
    let ready = parents.values().filter_map(|&(pin, n)| (n == 0).then_some(pin)).collect();
    dependency_order(parents, ready).map(|_| ()).ok_or_else(|| "cycle".into())
}

// Keep roots in caller order. A shared dependency follows its last parent.
fn dependency_order<'a>(
    mut parents: BTreeMap<&String, (&'a Pin, usize)>,
    mut ready: Vec<&'a Pin>,
) -> Option<Vec<&'a Pin>> {
    let mut next = 0;
    while let Some(&pin) = ready.get(next) {
        next += 1;
        for child in &pin.deps {
            let Some((dep, n)) = parents.get_mut(child) else { continue };
            *n -= 1;
            if *n == 0 { ready.push(*dep); }
        }
    }
    (next == parents.len()).then_some(ready)
}

type LinkInput = (String, PathBuf, String, Option<String>);

// Link each static archive before any libraries that supply its symbols.
pub(super) fn link_inputs(mf: &Manifest, packages: &[String]) -> Result<Vec<LinkInput>, String> {
    if mf.deps.is_empty() && packages.is_empty() { return Ok(Vec::new()); }
    let text = metadata(&mf.lock_root.join("qq.lock"))?.ok_or("missing_lock")?;
    let pins = parse(&text)?;
    let mut live = edges::LivePaths::new(&mf.deps, &pins);
    let mut parents: BTreeMap<_, (&Pin, usize)> = BTreeMap::new();
    let mut add = |name, count, active: &mut Vec<_>| -> Result<(), String> {
        use std::collections::btree_map::Entry;
        match parents.entry(name) {
            Entry::Occupied(mut e) => e.get_mut().1 += count,
            Entry::Vacant(e) => {
                let pin = pins.get(name).ok_or_else(|| format!("not_locked:{name}"))?;
                e.insert((pin, count));
                active.push(pin);
            }
        }
        Ok(())
    };
    let mut active = Vec::new();
    for name in mf.deps.keys() { add(name, 0, &mut active)?; }
    let mut next = 0;
    let mut mounted = Some(packages);
    loop {
        if let Some(&pin) = active.get(next) {
            for child in &pin.deps { add(child, 1, &mut active)?; }
            next += 1;
        } else if let Some(extra) = mounted.take() {
            // Include lock-only imports after the declarations and their dependencies.
            for name in extra { add(name, 0, &mut active)?; }
        } else { break; }
    }
    active.retain(|pin| parents[&pin.name].1 == 0);
    let order = dependency_order(parents, active).ok_or("link_cycle")?;
    let mut dirs = Vec::with_capacity(order.len());
    for pin in order {
        let origin = live.origin(mf, &pins, pin)?;
        let (dir, text) = origin.link_manifest()?;
        let deps = child_deps(&text)?;
        live.check(&mf.lock_root, &pins, pin, &deps, &origin)?;
        let expected_sha = origin.expected_sha().map(str::to_owned);
        dirs.push((pin.name.clone(), dir, text, expected_sha));
    }
    Ok(dirs)
}

fn parse(text: &str) -> Result<BTreeMap<String, Pin>, String> {
    let mut pins = BTreeMap::new();
    let mut keys = BTreeSet::new();
    let mut edges = 0;
    let mut index_edges = 0;
    let mut active: Option<Pin> = None;
    for line in fields(text) {
        if line.is_empty() { return Err("lock_bad_line".into()); }
        if line.starts_with('[') && line.ends_with(']') {
            if let Some(pin) = active.take() { finish(pin, &mut pins, &mut edges)?; }
            keys.clear();
            if line.strip_prefix("[[").and_then(|s| s.strip_suffix("]]")).is_some_and(|s| s.trim() == "pkg") {
                active = Some(Pin::default());
            }
        } else if let Some(row) = &mut active {
            let (k, v) = pair(line)?.ok_or("lock_bad_line")?;
            if !keys.insert(k.clone()) { return Err(format!("lock_dup_key:{k}")); }
            match k.as_ref() {
                "name" => row.name = scalar(v)?.into_owned(),
                "source" => row.source = scalar(v)?.into_owned(),
                "commit" => row.commit = scalar(v)?.into_owned(),
                "sha256" => row.sha = scalar(v)?.into_owned(),
                "deps" => row.deps = array(v).ok_or("lock_bad_deps")?.into_iter().collect(),
                "index_deps" => {
                    let values = array(v).ok_or("lock_bad_index_deps")?;
                    index_edges += values.len();
                    if index_edges > MAX_EDGES { return Err("resolve_limit_edges".into()); }
                    row.index_deps = Some(values.into_iter().collect());
                }
                "version" => row.version = scalar(v)?.into_owned(),
                "effects" => { scalar(v)?; }
                _ => {}
            }
        }
    }
    if let Some(pin) = active { finish(pin, &mut pins, &mut edges)?; }
    edges::check_index(&pins)?;
    if edges > 0 { check_cycles(&pins)?; }
    Ok(pins)
}

// The first queued reference chooses a module's name and import scope.
// Other references to the same file can carry different lock identities.
pub(super) struct Source {
    pub path: PathBuf,
    pub owner: Option<String>,
    pub entry: bool,
}

impl Source {
    pub fn local(path: PathBuf) -> Self { Self { path, owner: None, entry: false } }

    fn locked(path: PathBuf, name: &str, entry: bool) -> Self {
        Self { path, owner: Some(name.to_owned()), entry }
    }
}

pub(super) struct LookupError {
    pub message: String,
    pub ancestor: bool,
}

impl From<String> for LookupError {
    fn from(message: String) -> Self { Self { message, ancestor: false } }
}

#[derive(Default)]
pub(super) struct Packages {
    pins: Option<BTreeMap<String, Pin>>,
    missing: bool,
    scope: scope::Scope,
    live: edges::LivePaths,
    covers: BTreeMap<String, PathBuf>,
    interiors: BTreeMap<String, String>,
    trees: BTreeMap<Origin, Tree>,
    pub mounted: BTreeMap<String, Origin>,
}

fn source_matches(project: &Path, lock: &Path, name: &str, wanted: &str, source: &str) -> bool {
    if let Some(version) = wanted.strip_prefix("registry:") {
        return registry_version(source, name).is_some_and(|actual| requirement::satisfies(actual, version));
    }
    if wanted.starts_with("git:") && wanted.ends_with('#') { return false; }
    if let (Some(a), Some(b)) = (wanted.strip_prefix("path:"), source.strip_prefix("path:")) {
        let (a, b) = (project.join(a), lock.join(b));
        if a == b { return true; }
        return edges::same_checkout(&a, &b);
    }
    wanted == source
}

// Each name identifies one immutable vendor row for this load.
struct SourceCovers<'a> {
    live: &'a edges::LivePaths,
    checked: &'a mut BTreeMap<String, PathBuf>,
    interiors: &'a mut BTreeMap<String, String>,
}

// Sync records transitive paths using the real checkout. If this lost the
// parent spelling, follow its manifest edges inside the verified snapshot.
// Each child establishes its own subtree, never an unrelated sibling.
fn declares_nested(
    root: &Path, pins: &BTreeMap<String, Pin>, outer: &Pin, base: &Path, dir: &Path, nested: &Path,
    interiors: &mut BTreeMap<String, String>,
) -> bool {
    let mut pending = vec![(outer, PathBuf::new())];
    let mut seen = BTreeSet::from([&outer.name]);
    while let Some((pin, at)) = pending.pop() {
        let Ok(Some(doc)) = metadata(&dir.join(&at).join("qq.toml")) else { continue };
        let Ok(deps) = child_deps(&doc) else { continue };
        for (name, spec) in deps {
            let Some(rel) = spec.strip_prefix("path:") else { continue };
            if !pin.deps.contains(&name) || seen.contains(&name) { continue; }
            let Some(next) = pins.get(&name) else { continue };
            let Some(source) = next.source.strip_prefix("path:") else { continue };
            let child = at.join(rel);
            if !pkg_tree::covered_checkout(Path::new(""), &child) { continue; }
            let path = pkg_tree::normalized(&child);
            if path.as_os_str().is_empty() { continue; }
            let expected = base.join(&path);
            let contains = pkg_tree::covered_checkout(&expected, nested);
            if !contains && next.deps.is_empty() { continue; }
            let Some((_, key)) = edges::missing_paths(&root.join(source)) else { continue };
            if key != expected { continue; }
            if key == nested { return true; }
            // Cache only a matching intermediate pin in this exact outer snapshot.
            if interiors.get(&name) != Some(&outer.name) {
                if !pkg_tree::nested_pin(dir, &path, &next.sha) { continue; }
                interiors.insert(name, outer.name.clone());
            }
            if contains { return true; }
            seen.insert(&next.name);
            pending.push((next, path));
        }
    }
    false
}

// Keep the bytes verified for this pin. Only their module paths can be
// shared with an equivalent copy in an enclosing checkout or another alias.
fn shared_root(
    root: &Path, pins: &BTreeMap<String, Pin>, pin: &Pin, sources: SourceCovers<'_>, origin: &Origin, tree: &Tree,
) -> Option<PathBuf> {
    let Origin::Vendor { dir, checkout: Some(path), .. } = origin else { return None };
    let verified = dir.canonicalize().ok()?;
    let relative = tree.root.strip_prefix(&verified).ok()?;
    sources.checked.insert(pin.name.clone(), verified);
    edges::enclosing_snapshot(root, pins, pin, path, Some(sources), |cover| {
        let selected = cover.snapshot.join(path.strip_prefix(cover.checkout).ok()?);
        // An empty directory can change the default source root without
        // changing the pinned files. Keep this package's original choice.
        if relative.as_os_str().is_empty() { return Some(selected); }
        let target = pkg_tree::snapshot_dir(&selected, relative)?;
        pkg_tree::directory(&target).ok()?.then_some(target)
    })
}

impl Packages {
    // Checking an unused import must not mount a new package in the program.
    pub fn policy_view(&self) -> Self {
        Self { pins: self.pins.clone(), live: self.live.clone(), ..Self::default() }
    }

    pub fn tree(&self, name: &str) -> &Tree {
        &self.trees[&self.mounted[name]]
    }

    pub fn owners<'a>(&'a self, path: &'a Path) -> impl Iterator<Item = &'a str> {
        self.mounted.iter().filter(move |(_, key)| self.trees[*key].sources.contains_key(path))
            .map(|(name, _)| name.as_str())
    }

    pub fn peer(&self, owner: &str, dir: &Path, imp: &str) -> Result<Option<Source>, String> {
        let tree = self.tree(owner);
        let rel = qq_file(imp)?;
        Ok([dir, &tree.root].into_iter().map(|base| base.join(&rel)).find(|p| tree.sources.contains_key(p))
            .map(|path| Source::locked(path, owner, false)))
    }

    pub fn confirm_source(&self, source: &Source, confirmed: &mut BTreeSet<String>) {
        let Some(name) = source.owner.as_ref() else { return };
        self.live.confirm_children(&self.pins.as_ref().unwrap()[name], confirmed);
    }

    // Explicit imports prefer a lock pin, implicit peers prefer the local source tree.
    pub fn resolve(
        &mut self, mf: &Manifest, parent: Option<&str>, imp: &str, explicit: bool, imports: &[(&str, String)],
    ) -> Result<Option<Source>, LookupError> {
        let (lock, deps) = (&mf.lock_root, &mf.deps);
        if self.missing || imp.starts_with("./") || imp.starts_with("std/") { return Ok(None); }
        let (name, rest) = imp.split_once('/').unwrap_or((imp, ""));
        if !valid_name(name) { return Ok(None); }
        if self.pins.is_none() {
            let Some(text) = metadata(&lock.join("qq.lock"))? else { self.missing = true; return Ok(None) };
            let pins = parse(&text)?;
            self.live = edges::LivePaths::new(deps, &pins);
            self.pins = Some(pins);
        }
        let pins = self.pins.as_ref().unwrap();
        if let Some(owner) = parent && owner != name && !pins[owner].deps.contains(name) {
            return Ok(None);
        }
        let Some(pin) = pins.get(name) else {
            if explicit && parent.is_none() && deps.contains_key(name) { return Err("not_locked".to_string().into()); }
            return Ok(None);
        };
        if parent.is_none() && !self.scope.visible(mf, pins, name)? { return Ok(None); }
        if !self.mounted.contains_key(name) {
            let origin = self.live.import_origin(mf, pins, pin, imports).map_err(|mut e| {
                e.ancestor &= parent.is_none();
                e
            })?;
            if !self.trees.contains_key(&origin) {
                self.trees.insert(origin.clone(), origin.load()?);
            }
            // A shared tree can be mounted by different lock rows. Check each parent's edges.
            self.live.check(lock, pins, pin, &self.trees[&origin].deps, &origin)?;
            let sources = SourceCovers { live: &self.live, checked: &mut self.covers, interiors: &mut self.interiors };
            if let Some(root) = shared_root(lock, pins, pin, sources, &origin, &self.trees[&origin]) {
                let tree = self.trees.get_mut(&origin).unwrap();
                tree.sources = std::mem::take(&mut tree.sources).into_iter().map(|(path, text)| {
                    (root.join(path.strip_prefix(&tree.root).unwrap()), text)
                }).collect();
                tree.root = root;
            }
            self.mounted.insert(name.to_string(), origin);
        }
        Ok(self.tree(name).imported_path(name, rest)?.map(|path| Source::locked(path, name, rest.is_empty())))
    }
}

pub(super) fn qq_file(path: &str) -> Result<PathBuf, String> {
    let rel = pkg_tree::relative(path)?;
    let mut p = PathBuf::from(rel.as_ref());
    if p.as_os_str().is_empty() { return Err("empty package path".into()); }
    if !rel.ends_with(".qq") { p.add_extension("qq"); }
    Ok(p)
}
