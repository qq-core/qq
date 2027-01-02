//! Parse project metadata, dependency specifications and package policy in qq.toml.
use super::{
    Dependencies, MAX_PACKAGES, array, drive_relative_path, fields, pair, requirement, scalar, strings,
    strings::outside_strings, unquoted, valid_name, version,
};
use crate::cli::pkg_policy::UnsafePolicy;
use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};

fn dep_string(raw: &str) -> Option<Cow<'_, str>> {
    if strings::multiline(raw) || !raw.starts_with(['"', '\'']) { return None; }
    scalar(raw).ok()
}

fn spec(value: &str) -> Option<String> {
    // Dependency edits replace a single line, including any extra inline fields.
    if value.contains('\n') { return None; }
    let Some(mut body) = value.strip_prefix('{').and_then(|s| s.strip_suffix('}')) else {
        let v = dep_string(value)?;
        return requirement::valid(&v).then(|| format!("registry:{v}"));
    };
    let mut parts = BTreeMap::new();
    while !body.is_empty() {
        let mut depth = 0usize;
        let mut cut = body.len();
        for (i, b) in outside_strings(body) {
            match b {
                b'[' | b'{' => depth += 1,
                b']' | b'}' => depth = depth.checked_sub(1)?,
                b',' if depth == 0 => { cut = i; break; }
                _ => {}
            }
        }
        if depth != 0 || cut + 1 == body.len() { return None; }
        let part = body[..cut].trim();
        body = body[cut..].strip_prefix(',').unwrap_or("");
        if part.is_empty() { return None; }
        let (k, raw) = pair(part).ok()??;
        if !matches!(k.as_ref(), "path" | "git" | "rev" | "url" | "version") { continue; }
        let v = dep_string(raw)?;
        if v.is_empty() || (k == "version" && !requirement::valid(&v)) { return None; }
        if parts.insert(k, v).is_some() { return None; }
    }
    for key in ["path", "git", "url", "version"] {
        let Some(v) = parts.get(key) else { continue };
        if key == "path" && drive_relative_path(v) { return None; }
        return Some(match key {
            "version" => format!("registry:{v}"),
            "git" => {
                let rev = parts.get("rev").map_or("HEAD", Cow::as_ref);
                if !super::source::git(v, rev) { return None; }
                format!("git:{v}#{rev}")
            }
            "url" if !super::source::https(v) => return None,
            _ => format!("{key}:{v}"),
        });
    }
    None
}

// The root and [package] share these two metadata fields.
pub(in crate::cli) fn project_name(s: &str) -> bool {
    s.len() <= 64 && s.starts_with(|c: char| c.is_ascii_alphabetic() || c == '_')
        && s.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-'))
}

// Split the TOML path before decoding. A quoted dot belongs to the key.
pub(in crate::cli) fn component(raw: &str) -> Result<(Cow<'_, str>, &str), String> {
    let (head, tail) = if let Some(i) = unquoted(raw, b'.') {
        let tail = raw[i + 1..].trim();
        if tail.is_empty() { return Err("bad_manifest".into()); }
        (raw[..i].trim(), tail)
    } else { (raw.trim(), "") };
    if strings::multiline(head) { return Err("bad_manifest".into()); }
    if head.starts_with(['"', '\'']) {
        let (key, rest) = strings::manifest_field(head, true).ok_or("bad_escape")?;
        if !rest.is_empty() { return Err("bad_escape".into()); }
        return Ok((key, tail));
    }
    if head.is_empty() || !head.bytes().all(|b| b.is_ascii_alphanumeric() || matches!(b, b'_' | b'-')) {
        return Err("bad_manifest".into());
    }
    Ok((head.into(), tail))
}

// Consume complete array values even in unrelated tables. A nested row may look like a header.
pub(in crate::cli) fn value<'a>(
    raw: &'a str, lines: &mut impl Iterator<Item = &'a str>, error: &str,
) -> Result<Cow<'a, str>, String> {
    let mut body = Cow::Borrowed(raw);
    if raw.starts_with(['[', '{']) {
        // An inline table can contain a multiline array.
        let mut depth = 0usize;
        let mut line = raw;
        loop {
            for (_, b) in outside_strings(line) {
                match b {
                    b'[' => depth += 1,
                    b']' => depth = depth.checked_sub(1).ok_or(error)?,
                    _ => {}
                }
            }
            if depth == 0 { break; }
            line = lines.next().filter(|line| !line.is_empty()).ok_or(error)?;
            body.to_mut().push('\n');
            body.to_mut().push_str(line);
        }
    }
    Ok(body)
}

type Tables = (Dependencies, Dependencies, UnsafePolicy);

/// Read the project metadata, dependencies and capability policy.
pub(in crate::cli) fn tables(text: &str) -> Result<Tables, String> {
    parse_tables(text, true)
}

pub(in crate::cli) fn child_deps(text: &str) -> Result<Dependencies, String> {
    parse_tables(text, false).map(|(deps, _, _)| deps)
}

pub(super) fn parse_tables(text: &str, root: bool) -> Result<Tables, String> {
    read_tables(text, root, None)
}

// The normal loader diagnoses invalid manifests. Never derive a path from one.
pub(in crate::cli) fn build_name(text: &str) -> Option<String> {
    let mut name = None;
    read_tables(text, true, Some(&mut name)).ok()?;
    name
}

fn read_tables(text: &str, root: bool, mut name_out: Option<&mut Option<String>>) -> Result<Tables, String> {
    let mut deps = Dependencies::new();
    let mut dev_deps = Dependencies::new();
    let mut rules = UnsafePolicy::default();
    let mut lines = fields(text);
    let mut section = "";
    let mut seen = BTreeSet::new();
    let mut skipped = BTreeSet::new();
    while let Some(line) = lines.next() {
        let header = line.starts_with('[');
        let repeated = line.starts_with("[[");
        let grant = section == "allow-unsafe";
        let (path, body) = if header {
            let (prefix, suffix) = if repeated { ("[[", "]]") } else { ("[", "]") };
            let path = line.strip_prefix(prefix).and_then(|s| s.strip_suffix(suffix)).ok_or("bad_manifest")?;
            (path, Cow::Borrowed(""))
        } else {
            let bad = match section {
                "allow-unsafe" => "bad_allow_unsafe_line",
                "deps" | "dev-deps" => "bad_dep_line",
                _ => "bad_manifest",
            };
            let eq = unquoted(line, b'=').ok_or(bad)?;
            let raw = line[eq + 1..].trim();
            if raw.is_empty() { return Err(bad.into()); }
            let body = value(raw, &mut lines, if grant { "bad_allow_unsafe" } else { bad })?;
            (&line[..eq], body)
        };
        let (mut key, mut tail) = component(path)?;
        if !header && section != "other" {
            // Package fields use the decoded leaf. Its parent components are table names.
            if path.contains('\\') {
                let mut leaf = path;
                while let Some(i) = unquoted(leaf, b'.') { leaf = &leaf[i + 1..]; }
                if component(leaf)?.0.contains('\0') { return Err("bad_escape".into()); }
            }
            if body.starts_with('"') && body.contains('\\') { scalar(&body)?; }
        }
        // Grants in a dependency carry no authority. Each table still has unique keys.
        if header { skipped.clear(); }
        if !header && (section == "other" || (grant && !root)) {
            if !skipped.insert((key.clone(), tail)) {
                return Err(if grant { format!("dup_allow_unsafe:{key}") } else { "bad_manifest".into() });
            }
            continue;
        }
        if !header && (grant || section == "deps" || section == "dev-deps") {
            if !tail.is_empty() {
                return Err(if grant { "bad_allow_unsafe".into() } else { format!("bad_pkg:{key}") });
            }
            if !valid_name(&key) { return Err(format!("bad_pkg:{key}")); }
            if grant {
                rules.insert(key.into_owned(), array(&body).ok_or("bad_allow_unsafe")?)?;
            } else {
                let table = if section == "deps" { &mut deps } else { &mut dev_deps };
                if table.contains_key(key.as_ref()) { return Err(format!("dup_dep:{key}")); }
                if table.len() == MAX_PACKAGES { return Err("resolve_limit_packages".into()); }
                let src = spec(&body).ok_or_else(|| format!("bad_spec:{key}"))?;
                table.insert(key.into_owned(), src);
            }
            continue;
        }
        let nested = (header || section.is_empty()) && key == "package" && !tail.is_empty();
        if nested {
            // A dotted assignment already defines its parent table.
            if !header { seen.insert("package"); }
            (key, tail) = component(tail)?;
        }
        let quoted = tail.is_empty() && body.starts_with(['"', '\'']);
        match key.as_ref() {
            "name" | "version" => {
                let (name, bad) = if key == "name" { ("name", "bad_name") } else { ("version", "bad_version") };
                if !quoted || !seen.insert(name) { return Err(bad.into()); }
                let v = scalar(&body)?;
                let valid = if name == "name" { project_name(&v) } else { version(&v) };
                if !valid { return Err(bad.into()); }
                if name == "name" && let Some(out) = name_out.take() { *out = Some(v.into_owned()); }
            }
            "deps" | "dev-deps" | "allow-unsafe" | "package" => {
                if !header || repeated || nested || !tail.is_empty() { return Err("bad_manifest".into()); }
                let (name, dup) = match key.as_ref() {
                    "deps" => ("deps", "dup_deps_section"),
                    "dev-deps" => ("dev-deps", "dup_dev_deps_section"),
                    "allow-unsafe" => ("allow-unsafe", "dup_allow_unsafe_section"),
                    _ => ("package", "bad_manifest"),
                };
                if !seen.insert(name) { return Err(dup.into()); }
                section = name;
            }
            _ if header => section = "other",
            "entry" | "src" | "src_dir" | "std" if section.is_empty() && !nested && !quoted =>
                return Err("bad_manifest".into()),
            _ => {}
        }
    }
    Ok((deps, dev_deps, rules))
}
