use super::Manifest;
use std::borrow::Cow;
use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::{env, fs};

pub(in crate::cli) fn input_dir(file: Option<&Path>) -> Cow<'_, Path> {
    match file.and_then(Path::parent).filter(|dir| !dir.as_os_str().is_empty()) {
        Some(dir) => Cow::Borrowed(dir),
        None => Cow::Owned(env::current_dir().unwrap_or_else(|_| PathBuf::from("."))),
    }
}

/// Return ordered package batches, or an empty plan for the existing single batch.
pub(in crate::cli) fn check_groups(files: &[PathBuf]) -> Vec<Vec<PathBuf>> {
    if files.len() < 2 || files[1..].iter().all(|file| file.parent() == files[0].parent()) {
        return Vec::new();
    }
    let mut dirs = HashMap::new();
    let mut packages = HashMap::new();
    let mut projects = Vec::new();
    let mut ids = Vec::with_capacity(files.len());
    let mut next = 1;
    let mut failed = false;
    for (i, file) in files.iter().enumerate() {
        let dir = input_dir(Some(file));
        let group = if let Some(&group) = dirs.get(dir.as_ref()) {
            group
        } else {
            let group = match Manifest::discover(&dir) {
                Ok(None) => 0,
                Ok(Some(m)) => {
                    let root = fs::canonicalize(&m.root).unwrap_or(m.root);
                    *packages.entry(root).or_insert_with(|| {
                        let project = next;
                        next += 1;
                        projects.push((i, project));
                        project
                    })
                }
                // Check failed discoveries separately so the loader reports their original error.
                Err(_) => {
                    failed = true;
                    next += 1;
                    next - 1
                }
            };
            dirs.insert(dir.into_owned(), group);
            group
        };
        ids.push(group);
    }
    if projects.len() < 2 && !failed {
        return Vec::new();
    }
    // Resolve ambiguous loose roots with the loader's local manifest checks.
    let project = match projects.as_slice() {
        [_, ..] if (projects.len() >= 2 || failed) && ids.contains(&0) => {
            let mut valid = projects.iter().filter_map(|&(i, id)| {
                let dir = input_dir(Some(&files[i]));
                matches!(Manifest::nearest(&dir, None, true), Ok(Some(_))).then_some(id)
            });
            let first = valid.next().unwrap_or(0);
            if valid.next().is_none() { first } else { 0 }
        }
        [(_, id)] => *id,
        _ => 0,
    };
    let mut slots = vec![None; next];
    let mut groups: Vec<Vec<PathBuf>> = Vec::new();
    for (file, group) in files.iter().zip(ids) {
        let id = if group == 0 { project } else { group };
        let slot = slots[id].get_or_insert_with(|| {
            let slot = groups.len();
            groups.push(Vec::new());
            slot
        });
        groups[*slot].push(file.clone());
    }
    if groups.len() < 2 { Vec::new() } else { groups }
}
