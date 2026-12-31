//! Keep snapshots with no current declarations available to older projects.
use super::{Manifest, Pin, edges, metadata, parse_tables, source_matches};
use std::collections::{BTreeMap, BTreeSet};

fn reachable(pins: &BTreeMap<String, Pin>, mut roots: BTreeSet<String>) -> BTreeSet<String> {
    let stack = roots.iter().filter_map(|name| pins.get(name)).collect();
    extend(pins, &mut roots, stack);
    roots
}

fn extend<'a>(pins: &'a BTreeMap<String, Pin>, roots: &mut BTreeSet<String>, mut stack: Vec<&'a Pin>) {
    while let Some(pin) = stack.pop() {
        for child in &pin.deps {
            if roots.insert(child.clone()) && let Some(next) = pins.get(child) { stack.push(next); }
        }
    }
}

fn snapshot_matches(mf: &Manifest, pin: &Pin, spec: &str) -> bool {
    if let (Some(expected), Some(locked)) = (spec.strip_prefix("path:"), pin.source.strip_prefix("path:")) {
        return edges::same_checkout(&mf.root.join(expected), &mf.lock_root.join(locked));
    }
    source_matches(&mf.root, &mf.lock_root, &pin.name, spec, &pin.source)
}

// Keep possible routes separate from the snapshots confirmed for this invocation.
#[derive(Default)]
struct Routes {
    pending: BTreeSet<String>,
    checked: BTreeSet<String>,
    recorded: BTreeSet<String>,
    parents: Option<edges::Parents>,
}

impl Routes {
    fn start(pins: &BTreeMap<String, Pin>, roots: &BTreeSet<String>) -> Option<Self> {
        let pending: BTreeSet<_> = roots.iter().filter(|n| pins[*n].source.starts_with("path:")).cloned().collect();
        if pending.is_empty() { return None; }
        let recorded = reachable(pins, roots.difference(&pending).cloned().collect());
        Some(Self { pending, recorded, ..Self::default() })
    }

    fn visible(&mut self, mf: &Manifest, pins: &BTreeMap<String, Pin>, target: &str) -> bool {
        if self.recorded.contains(target) || pins[target].source.starts_with("path:") { return true; }
        if self.pending.is_empty() || self.checked.contains(target) { return false; }
        let graph = self.parents.get_or_insert_with(|| edges::Parents::new(pins, pins.keys()));
        let need = graph.relevant(target);
        let mut work: Vec<_> = need.iter().copied().filter(|n| self.pending.contains(*n)).collect();
        while let Some(name) = work.pop() {
            if !self.pending.remove(name) || self.recorded.contains(name) { continue; }
            self.checked.insert(name.to_owned());
            let parent = &pins[name];
            let mut fixed = Vec::new();
            match edges::route(&mf.lock_root, pins, parent) {
                Err(_) => continue,
                Ok(edges::Route::Recorded) => {
                    self.recorded.insert(name.to_owned());
                    fixed.push(parent);
                }
                Ok(edges::Route::Live) => {
                    for child in &parent.deps {
                        let Some(pin) = pins.get(child) else { continue };
                        if !pin.source.starts_with("path:") {
                            if self.recorded.insert(child.clone()) { fixed.push(pin); }
                        } else if !self.checked.contains(child) && self.pending.insert(child.clone())
                            && need.contains(child.as_str()) {
                            work.push(child.as_str());
                        }
                    }
                }
            }
            extend(pins, &mut self.recorded, fixed);
            if self.recorded.contains(target) { return true; }
        }
        self.checked.insert(target.to_owned());
        false
    }
}

#[derive(Default)]
pub(super) struct Scope {
    active: Option<BTreeSet<String>>,
    inactive: Option<BTreeSet<String>>,
    routes: Option<Routes>,
    siblings_read: bool,
}

impl Scope {
    fn mark_active(&mut self, mf: &Manifest, pins: &BTreeMap<String, Pin>) {
        let mut current = BTreeSet::new();
        let mut stale = BTreeSet::new();
        for (name, spec) in &mf.deps {
            let Some(pin) = pins.get(name) else { continue; };
            let dev = mf.dev_deps.get(name).filter(|d| mf.include_dev && *d != spec);
            let roots = if snapshot_matches(mf, pin, spec)
                && dev.is_none_or(|req| snapshot_matches(mf, pin, req)) {
                &mut current
            } else {
                &mut stale
            };
            roots.insert(name.clone());
        }
        self.routes = Routes::start(pins, &current);
        self.active = Some(reachable(pins, current));
        // A stale route cannot supply a lock-only snapshot. A current route wins.
        if !stale.is_empty() {
            if !mf.include_dev { stale.extend(mf.dev_deps.keys().cloned()); }
            self.inactive = Some(reachable(pins, stale));
        }
    }

    pub(super) fn visible(
        &mut self, mf: &Manifest, pins: &BTreeMap<String, Pin>, name: &str,
    ) -> Result<bool, String> {
        // Keep the source loader's diagnostics for direct requirements.
        if mf.deps.contains_key(name) {
            return Ok(true);
        }
        if mf.deps.is_empty() && mf.siblings.is_empty() && (mf.include_dev || mf.dev_deps.is_empty()) {
            return Ok(true);
        }
        if self.active.is_none() { self.mark_active(mf, pins); }
        if self.active.as_ref().is_some_and(|active| active.contains(name)) {
            return Ok(self.routes.as_mut().is_none_or(|routes| routes.visible(mf, pins, name)));
        }
        let blocked = self.inactive.get_or_insert_with(|| {
            if mf.include_dev { BTreeSet::new() }
            else { reachable(pins, mf.dev_deps.keys().cloned().collect()) }
        });
        if blocked.contains(name) { return Ok(false); }
        if self.siblings_read { return Ok(true); }

        // A pin outside either local graph may be an older lock-only snapshot.
        let mut inactive = BTreeSet::new();
        for project in &mf.siblings {
            let text = metadata(&project.join("qq.toml"))?.ok_or("workspace_missing_member")?;
            let (regular, dev, _) = parse_tables(&text, false)?;
            inactive.extend(regular.into_keys().chain(dev.into_keys()).filter(|k| pins.contains_key(k)));
        }
        blocked.extend(reachable(pins, inactive));
        self.siblings_read = true;
        Ok(!blocked.contains(name))
    }
}
