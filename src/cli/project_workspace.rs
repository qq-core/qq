use std::borrow::Cow;
use std::collections::{BTreeMap, BTreeSet};
use std::fs;
use std::path::{Path, PathBuf};

const MAX_MEMBERS: usize = 512;

use crate::cli::pkg_lock::{
    component, manifest_field, metadata_bytes, quoted_key_hint, quoted_tail, toml_array, toml_fields, unquoted, value,
};

fn member_value(raw: &str) -> Result<Vec<String>, String> {
    let values = toml_array(raw).ok_or("workspace_bad_members")?;
    if values.is_empty() || values.len() > MAX_MEMBERS { return Err("workspace_member_count".into()); }
    let mut seen = BTreeSet::new();
    let mut out = Vec::with_capacity(values.len());
    for value in values {
        let rel = crate::cli::pkg_tree::relative(&value)
            .map_err(|_| format!("workspace_unsafe_member:{value}"))?;
        if rel.is_empty() || rel == "." { return Err(format!("workspace_unsafe_member:{value}")); }
        if !seen.insert(rel.to_string()) { return Err(format!("workspace_duplicate_member:{value}")); }
        out.push(rel.into_owned());
    }
    Ok(out)
}

// Only a root workspace table affects nested package discovery. A project
// called "workspace" is a valid dependency under [deps].
fn workspace_key(s: &str) -> bool {
    let raw = s.trim_start_matches(['[', ' ', '\t', '\r']);
    if let Some((key, rest)) = quoted_key_hint(raw) {
        if key == "workspace" { return true; }
        // A missing key quote can make the value's opening quote look like its closer.
        let next = rest.trim_start_matches([' ', '\t', '\r']);
        return key.starts_with("workspace.") && raw[..raw.len() - rest.len()].contains('=')
            && !next.is_empty() && !next.starts_with(['.', ']', '=', '#']);
    }
    let bare = raw.strip_prefix(['"', '\'']).unwrap_or(raw);
    bare.strip_prefix("workspace").is_some_and(|tail| {
        tail.is_empty() || tail.starts_with(['.', ']', '=', ' ', '\t', '\r', '#'])
    })
}

fn workspace_hint(text: &str) -> bool {
    let (mut top, mut quote, mut multiline) = (true, 0, false);
    for line in text.lines() {
        if !multiline {
            quote = 0;
            let line = line.trim_start_matches([' ', '\t', '\r']);
            let table = line.starts_with('[');
            if (top || table) && workspace_key(line) { return true; }
            if table { top = false; continue; }
        }
        let mut bytes = line.as_bytes();
        while let Some((&b, rest)) = bytes.split_first() {
            bytes = rest;
            if quote != 0 {
                if quote == b'"' && b == b'\\' && !bytes.is_empty() {
                    bytes = &bytes[1..];
                } else if b == quote {
                    if !multiline {
                        quote = 0;
                    } else if bytes.starts_with(&[quote; 2]) {
                        bytes = &bytes[2..];
                        while bytes.first() == Some(&quote) { bytes = &bytes[1..]; }
                        quote = 0;
                        multiline = false;
                    }
                }
            } else if b == b'#' {
                break;
            } else if matches!(b, b'"' | b'\'') {
                quote = b;
                multiline = bytes.starts_with(&[b; 2]);
                if multiline { bytes = &bytes[2..]; }
            }
        }
    }
    false
}

#[derive(Clone, Copy, Eq, PartialEq)]
enum Definition { Implicit, Dotted, Table, ArrayTable, Value }

#[derive(Default)]
struct WorkspaceKeys<'a> {
    keys: BTreeMap<(usize, Cow<'a, str>), (usize, Definition)>,
    next: usize,
    stored: usize,
    limit: usize,
    section_len: usize,
    joined: BTreeSet<usize>,
}

// A dotted section selector quotes only ambiguous segments. The parser keeps the
// decoded key and charges the escaped spelling only when storing a selector.
fn selector_extra(key: &str) -> usize {
    if !key.is_empty() && !key.starts_with('"') && !key.contains('.') { return 0; }
    2 + key.bytes().map(|b| match b {
        b'"' | b'\\' => 1,
        0..=31 | 127 => 5,
        _ => 0,
    }).sum::<usize>()
}

const BAD_MANIFEST: &str = "bad_workspace_manifest";

impl<'a> WorkspaceKeys<'a> {
    fn insert(&mut self, parent: usize, key: Cow<'a, str>, kind: Definition) -> Result<usize, &'static str> {
        use Definition::*;
        let entry = self.keys.entry((parent, key)).or_insert((0, Implicit));
        if entry.0 != 0 {
            match (entry.1, kind) {
                (Value, _) | (_, Value) => return Err(BAD_MANIFEST),
                (_, Implicit) | (Dotted, Dotted) => return Ok(entry.0),
                (Implicit, Table | Dotted) => { entry.1 = kind; return Ok(entry.0); }
                // A new array element owns its own keys. Child tables use the latest element.
                (ArrayTable, ArrayTable) => {}
                _ => return Err(BAD_MANIFEST),
            }
        }
        self.next += 1;
        *entry = (self.next, kind);
        Ok(self.next)
    }

    fn define(
        &mut self, mut parent: usize, mut key: Cow<'a, str>, mut tail: &'a str, kind: Definition,
    ) -> Result<usize, &'static str> {
        let field = kind == Definition::Value;
        let ancestor = if field { Definition::Dotted } else { Definition::Implicit };
        let (mut prefix, mut extra) = (0, 0);
        while !tail.is_empty() {
            prefix += key.len() + 1;
            extra += selector_extra(&key);
            parent = self.insert(parent, key, ancestor)?;
            (key, tail) = component(tail).map_err(|_| BAD_MANIFEST)?;
        }
        // Inline tables are stored as raw values. Documents cache one selector per parent.
        if self.limit != 0 {
            self.stored += prefix + key.len();
            let added = if !field {
                extra += selector_extra(&key);
                self.section_len = prefix + key.len() + extra;
                if extra == 0 { 0 } else { self.section_len }
            } else if prefix != 0 && (self.section_len != 0 || extra != 0) && self.joined.insert(parent) {
                // A section contributes the separator that a root selector omits.
                self.section_len + prefix + extra - usize::from(self.section_len == 0)
            } else { 0 };
            if added != 0 {
                self.stored += added;
                if self.stored > self.limit { return Err(BAD_MANIFEST); }
            }
        }
        self.insert(parent, key, kind)
    }
}

fn header_path(line: &str) -> Option<(&str, Definition)> {
    if let Some(raw) = line.strip_prefix("[[") {
        return Some((raw.strip_suffix("]]")?, Definition::ArrayTable));
    }
    Some((line.strip_prefix('[')?.strip_suffix(']')?, Definition::Table))
}

fn digits(raw: &[u8], radix: u32) -> Option<&[u8]> {
    let digit = |byte| char::from(byte).is_digit(radix);
    if !digit(*raw.first()?) { return None; }
    let mut end = 1;
    while let Some(&byte) = raw.get(end) {
        if digit(byte) { end += 1; }
        else if byte == b'_' { if !digit(*raw.get(end + 1)?) { return None; } end += 2; }
        else { break; }
    }
    Some(&raw[end..])
}

fn fixed_decimal(raw: &[u8]) -> Option<u32> {
    raw.iter().try_fold(0, |n, &b| Some(n * 10 + char::from(b).to_digit(10)?))
}

fn workspace_time(raw: &[u8], date: Option<(u32, u32, u32)>) -> Option<()> {
    if raw.len() < 8 || raw[2] != b':' || raw[5] != b':' { return None; }
    let (hour, minute, second) = (fixed_decimal(&raw[..2])?, fixed_decimal(&raw[3..5])?, fixed_decimal(&raw[6..8])?);
    if hour > 23 || minute > 59 || second > 60 { return None; }
    let mut zone = &raw[8..];
    if let Some(frac) = zone.strip_prefix(b".") {
        let count = frac.iter().take_while(|b| b.is_ascii_digit()).count();
        if count == 0 { return None; }
        zone = &frac[count..];
    }
    if zone.is_empty() { return Some(()); }
    let (month, day, last) = date?;
    let offset = match zone {
        [b'Z' | b'z'] => 0,
        [b'+' | b'-', _, _, b':', _, _] => {
            let (hours, minutes) = (fixed_decimal(&zone[1..3])?, fixed_decimal(&zone[4..])?);
            if hours > 23 || minutes > 59 { return None; }
            hours * 60 + minutes
        }
        _ => return None,
    };
    if second != 60 { return Some(()); }
    let local_minute = hour * 60 + minute;
    let leap = if zone[0] == b'+' && offset != 0 {
        day == 1 && matches!(month, 1 | 7) && local_minute + 1 == offset
    } else { day == last && matches!(month, 6 | 12) && local_minute + offset == 1439 };
    leap.then_some(())
}

fn without_separators(token: &str) -> Cow<'_, str> {
    if token.contains('_') { Cow::Owned(token.replace('_', "")) } else { Cow::Borrowed(token) }
}

fn workspace_scalar(token: &str) -> Option<()> {
    if matches!(token, "true" | "false") { return Some(()); }
    let raw = token.as_bytes();
    if raw.len() >= 10 && raw[4] == b'-' && raw[7] == b'-' {
        let (year, month, day) = (fixed_decimal(&raw[..4])?, fixed_decimal(&raw[5..7])?, fixed_decimal(&raw[8..10])?);
        let last = match month {
            2 if year.is_multiple_of(4) && (!year.is_multiple_of(100) || year.is_multiple_of(400)) => 29,
            2 => 28,
            4 | 6 | 9 | 11 => 30,
            1 | 3 | 5 | 7 | 8 | 10 | 12 => 31,
            _ => return None,
        };
        if day == 0 || day > last { return None; }
        if raw.len() == 10 { return Some(()); }
        return match raw[10] {
            b'T' | b't' | b' ' => workspace_time(&raw[11..], Some((month, day, last))),
            _ => None,
        };
    }
    if raw.get(2) == Some(&b':') { return workspace_time(raw, None); }
    if let [b'0', base @ (b'x' | b'o' | b'b'), rest @ ..] = raw {
        let radix = match base { b'x' => 16, b'o' => 8, _ => 2 };
        if !digits(rest, radix)?.is_empty() { return None; }
        return i64::from_str_radix(&without_separators(&token[2..]), radix).ok().map(|_| ());
    }
    let unsigned = token.strip_prefix(['+', '-']).unwrap_or(token);
    if matches!(unsigned, "inf" | "nan") { return Some(()); }
    let mut rest = digits(unsigned.as_bytes(), 10)?;
    if unsigned.starts_with('0') && unsigned.len() - rest.len() != 1 { return None; }
    if rest.is_empty() { return without_separators(token).parse::<i64>().ok().map(|_| ()); }
    if let Some(frac) = rest.strip_prefix(b".") { rest = digits(frac, 10)?; }
    if let [b'e' | b'E', exp @ ..] = rest {
        let exp = if matches!(exp.first(), Some(b'+' | b'-')) { &exp[1..] } else { exp };
        rest = digits(exp, 10)?;
    }
    rest.is_empty().then_some(())
}

// Check group delimiters and inline key definitions before applying workspace rules.
fn workspace_value_tail(raw: &str, depth: usize) -> Option<&str> {
    let raw = raw.trim_start_matches([' ', '\t']);
    let first = *raw.as_bytes().first()?;
    if matches!(first, b'"' | b'\'') { return quoted_tail(raw); }
    if !matches!(first, b'[' | b'{') {
        let end = raw.find([',', ']', '}', '\r', '\n']).unwrap_or(raw.len());
        let token = raw[..end].trim_end_matches([' ', '\t']);
        workspace_scalar(token)?;
        return Some(&raw[end..]);
    }
    if depth == 64 { return None; }
    let array = first == b'[';
    let close = if array { ']' } else { '}' };
    let space = if array { [' ', '\t', '\r', '\n'].as_slice() } else { [' ', '\t'].as_slice() };
    let mut rest = raw[1..].trim_start_matches(space);
    if let Some(tail) = rest.strip_prefix(close) { return Some(tail); }
    let mut keys = WorkspaceKeys::default();
    loop {
        if !array {
            let eq = unquoted(rest, b'=')?;
            let path = &rest[..eq];
            if path.contains(['\r', '\n']) { return None; }
            let (key, path) = component(path).ok()?;
            keys.define(0, key, path, Definition::Value).ok()?;
            rest = &rest[eq+1..];
        }
        rest = workspace_value_tail(rest, depth + 1)?.trim_start_matches(space);
        if let Some(tail) = rest.strip_prefix(close) { return Some(tail); }
        rest = rest.strip_prefix(',')?.trim_start_matches(space);
        if array && let Some(tail) = rest.strip_prefix(close) { return Some(tail); }
    }
}

fn parse_members(text: &str, local: bool) -> Result<Option<Vec<String>>, String> {
    if !local && !text.contains("workspace") && !text.contains("\\u") && !text.contains("\\U") { return Ok(None); }
    match workspace_metadata(text) {
        // Unrelated ancestor manifests do not define this project's scope.
        Err(e) if e == BAD_MANIFEST && !workspace_hint(text) =>
            if local { Err("bad_manifest".into()) } else { Ok(None) },
        result => result,
    }
}

// Match project_paths. Blank lines and comments before a table belong to its
// lookahead. At EOF without a table, the whole document is the prefix.
fn entry_prefix(text: &str) -> &str {
    let (mut pos, mut end) = (0, 0);
    for raw in text.split_inclusive('\n') {
        pos += raw.len();
        match raw.trim_start_matches([' ', '\t', '\r']).as_bytes().first() {
            Some(b'[') => return &text[..end],
            None | Some(b'#' | b'\n') => {}
            _ => end = pos,
        }
    }
    text
}

// An implicit entry can point into a different package. Validate the selecting
// document before handing off, leaving later table errors to the package reader.
pub(super) fn validate_prefix(text: &str) -> Result<(), String> {
    let prefix = entry_prefix(text);
    let invalid = |s: &str| matches!(workspace_metadata(s), Err(e) if e == BAD_MANIFEST);
    // The apparent header might be part of an array or a multiline string.
    if !prefix.is_empty() && invalid(prefix) && (prefix.len() == text.len() || invalid(text)) {
        return Err("bad_manifest".into());
    }
    Ok(())
}

// Ignore unrelated ancestors even when their text is malformed. A recognizable
// workspace declaration still requires a complete, valid UTF-8 document.
fn ancestor_members(bytes: &[u8]) -> Result<Option<(&str, Vec<String>)>, String> {
    let text = match std::str::from_utf8(bytes) {
        Ok(text) => text,
        Err(_) if workspace_hint(&String::from_utf8_lossy(bytes)) => return Err(BAD_MANIFEST.into()),
        Err(_) => return Ok(None),
    };
    Ok(parse_members(text, false)?.map(|members| (text, members)))
}

fn workspace_metadata(text: &str) -> Result<Option<Vec<String>>, String> {
    // Match std/toml's dotted section storage budget without constructing joined strings.
    let mut keys = WorkspaceKeys { limit: text.len() * 4 + 4096, ..Default::default() };
    let mut section = 0;
    let (mut workspace, mut in_workspace, mut bad_table) = (false, false, false);
    let mut members = None;
    let mut lines = toml_fields(text).ok_or(BAD_MANIFEST)?;
    while let Some(line) = lines.next() {
        if line.starts_with('[') {
            let (header, kind) = header_path(line).ok_or(BAD_MANIFEST)?;
            let (key, tail) = component(header).map_err(|_| BAD_MANIFEST)?;
            in_workspace = key == "workspace";
            if in_workspace {
                workspace = true;
                bad_table |= kind != Definition::Table || !tail.is_empty();
            }
            section = keys.define(0, key, tail, kind)?;
            continue;
        }
        let eq = unquoted(line, b'=').ok_or(BAD_MANIFEST)?;
        let raw = line[eq+1..].trim();
        let mut last = raw;
        let body = value(raw, &mut lines.by_ref().inspect(|&s| last = s), BAD_MANIFEST)?;
        let bytes = if raw.starts_with(['"', '\'']) {
            let (text, tail) = manifest_field(raw, false).ok_or(BAD_MANIFEST)?;
            if !tail.is_empty() { return Err(BAD_MANIFEST.into()); }
            text.len()
        } else {
            if !workspace_value_tail(&body, 0).is_some_and(|tail| tail.trim().is_empty()) {
                return Err(BAD_MANIFEST.into());
            }
            // Both slices come from this document. Include comments and whitespace inside arrays.
            last.as_ptr().addr() - raw.as_ptr().addr() + last.len()
        };
        let (key, tail) = component(&line[..eq]).map_err(|_| BAD_MANIFEST)?;
        let field = if in_workspace {
            Some((Cow::Borrowed(key.as_ref()), tail))
        } else if section == 0 && key == "workspace" {
            workspace = true;
            if tail.is_empty() { bad_table = true; None }
            else { Some(component(tail).map_err(|_| BAD_MANIFEST)?) }
        } else { None };
        if let Some((name, rest)) = field {
            bad_table |= !rest.is_empty();
            if name == "members" && rest.is_empty() { members = Some(body); }
        }
        keys.define(section, key, tail, Definition::Value)?;
        keys.stored += bytes;
    }
    if bad_table { return Err("workspace_bad_table".into()); }
    if let Some(body) = members { return member_value(&body).map(Some); }
    if workspace { return Err("workspace_missing_members".into()); }
    Ok(None)
}

fn member_dirs(root: &Path, members: &[String]) -> Result<Vec<PathBuf>, String> {
    let mut dirs = Vec::with_capacity(members.len());
    let mut seen = BTreeMap::<PathBuf, bool>::new();
    let mut declared = BTreeSet::new();
    for member in members {
        let path = super::safe_manifest_path(root, member)
            .ok_or_else(|| format!("workspace_unsafe_member:{member}"))?;
        if !path.is_dir() { return Err(format!("workspace_missing_member:{member}")); }
        let path = fs::canonicalize(path).map_err(|e| e.to_string())?;
        if !declared.insert(path.clone()) { return Err(format!("workspace_duplicate_member:{member}")); }
        // A listed member must discover this root from its own directory.
        for dir in path.ancestors().take_while(|dir| *dir != root) {
            if let Some(&present) = seen.get(dir) {
                if dir == path && !present { return Err(format!("workspace_missing_member:{member}")); }
                break;
            }
            let manifest = dir.join("qq.toml");
            let text = metadata_bytes(&manifest, false).map_err(|err| {
                if let Ok(meta) = fs::symlink_metadata(&manifest) {
                    if meta.file_type().is_symlink() { return format!("symlinked manifest: {}", manifest.display()); }
                    if dir == path && !meta.is_file() { return format!("workspace_missing_member:{member}"); }
                }
                err
            })?.filter(|text| !text.is_empty());
            seen.insert(dir.to_owned(), text.is_some());
            if let Some(text) = text {
                if !matches!(ancestor_members(&text), Ok(None)) {
                    return Err(format!("workspace_nested_member:{member}"));
                }
            } else if dir == path {
                return Err(format!("workspace_missing_member:{member}"));
            }
        }
        dirs.push(path);
    }
    Ok(dirs)
}

pub(super) fn lock_root(project: &Path, manifest: &str) -> Result<(PathBuf, Vec<PathBuf>), String> {
    let project_canon = fs::canonicalize(project).map_err(|e| format!("canonicalize {}: {e}", project.display()))?;
    // An unlisted package can sit below a member at the 64-component limit. Match workspace discovery.
    for dir in project_canon.ancestors().take(128) {
        let members = if dir == project_canon {
            let Some(members) = parse_members(manifest, true)? else { continue };
            members
        } else {
            let Some(bytes) = metadata_bytes(&dir.join("qq.toml"), true)? else { continue };
            let Some((text, members)) = ancestor_members(&bytes)? else { continue };
            // A member load has not parsed the ancestor's remaining package tables yet.
            super::pkg_lock::child_deps(text).map_err(|_| BAD_MANIFEST)?;
            members
        };
        let mut dirs = member_dirs(dir, &members)?;
        if project_canon != dir && !dirs.contains(&project_canon) {
            return Err("workspace_package_missing".into());
        }
        dirs.retain(|d| d != &project_canon);
        if dir != project_canon { dirs.push(dir.to_owned()); }
        return Ok((dir.to_owned(), dirs));
    }
    Ok((project_canon, Vec::new()))
}

#[cfg(test)]
mod tests {
    #[test]
    fn parses_multiline_workspace_members_and_rejects_escapes() {
        let parse_members = |text: &str| super::parse_members(text, false);
        let parsed = parse_members("[workspace]\nmembers = [\n  \"./apps/api/\",\n  'libs/base',\n]\n").unwrap();
        assert_eq!(parsed.unwrap(), ["apps/api", "libs/base"]);
        assert_eq!(parse_members(r#""workspace"."memb\u0065rs"=["lib"]"#).unwrap().unwrap(), ["lib"]);
        assert_eq!(parse_members("[deps]\nworkspace = \"1.2.3\"\n").unwrap(), None);
        assert!(parse_members("[workspace]]\nmembers = [\"apps/api\"]\n").is_err());
        assert_eq!(parse_members("name = [oops\n").unwrap(), None);
        assert_eq!(parse_members("note = \"\\q\"").unwrap(), None);
        assert!(parse_members("note = \"\\q\"\n[workspace]\nmembers = ['src']").is_err());
        assert_eq!(parse_members("[workspace]\nversion = \"1.0.0\"\n").unwrap_err(), "workspace_missing_members");
        assert!(parse_members("[workspace]\nmembers = [\"../outside\"]\n").is_err());
        assert!(parse_members("[[workspace]]\nmembers = [\"apps/api\"]\n").is_err());
    }
}
