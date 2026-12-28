//! Read TOML strings with the same boundaries in project, dependency and link tables.
use std::borrow::Cow;

pub(super) fn multiline(s: &str) -> bool {
    s.starts_with("\"\"\"") || s.starts_with("'''")
}

// Return the decoded character and the unconsumed input. A continuation emits nothing.
fn escape(s: &str, multi: bool) -> Option<(Option<char>, &str)> {
    let mut chars = s.chars();
    let c = match chars.next()? {
        'n' => '\n', 'r' => '\r', 't' => '\t', 'b' => '\x08', 'f' => '\x0c',
        c @ ('"' | '\\') => c,
        c @ ('u' | 'U') => {
            let n = if c == 'u' { 4 } else { 8 };
            let cp = (0..n).try_fold(0, |x, _| Some((x << 4) | chars.next()?.to_digit(16)?))?;
            char::from_u32(cp)?
        }
        ' ' | '\t' | '\r' | '\n' if multi => {
            let mut rest = s.trim_start_matches([' ', '\t']);
            if !rest.starts_with(['\n', '\r']) { return None; }
            while rest.starts_with(['\n', '\r']) {
                rest = rest.strip_prefix('\r').unwrap_or(rest).strip_prefix('\n')?.trim_start_matches([' ', '\t']);
            }
            return Some((None, rest));
        }
        _ => return None,
    };
    Some((Some(c), chars.as_str()))
}

#[derive(Clone, Copy, PartialEq)]
enum Read { Scan, Decode, Hint }

// Scanning never allocates. Decoding borrows until the first escape or CRLF.
fn quoted(s: &str, mode: Read) -> Option<(Cow<'_, str>, &str)> {
    let bytes = s.as_bytes();
    let q = bytes[0];
    let multi = mode != Read::Hint && multiline(s);
    let mut i = if multi { 3 } else { 1 };
    if multi {
        if s[i..].starts_with("\r\n") { i += 2; }
        else if bytes.get(i) == Some(&b'\n') { i += 1; }
    }
    let mut start = i;
    let mut out: Option<String> = None;
    while let Some(&b) = bytes.get(i) {
        if b == q {
            let mut end = i + 1;
            if multi {
                // Four or five final quotes retain one or two in the value.
                while end - i < 5 && bytes.get(end) == Some(&q) { end += 1; }
                if end - i < 3 { i = end; continue; }
                i = end - 3;
            }
            let tail = &s[start..i];
            let body = match out {
                Some(mut value) => { value.push_str(tail); Cow::Owned(value) }
                None => Cow::Borrowed(tail),
            };
            return Some((body, &s[end..]));
        }
        let (ch, next) = match b {
            b'\\' if q == b'"' => {
                let (ch, rest) = escape(&s[i + 1..], multi)?;
                (ch, s.len() - rest.len())
            }
            b'\r' if multi && bytes.get(i + 1) == Some(&b'\n') => (Some('\n'), i + 2),
            b'\n' if multi => { i += 1; continue; }
            0..=8 | 10..=31 | 127 if mode != Read::Hint => return None,
            _ => { i += 1; continue; }
        };
        if mode != Read::Scan {
            let value = out.get_or_insert_with(String::new);
            value.push_str(&s[start..i]);
            if let Some(c) = ch { value.push(c); }
        }
        i = next;
        start = i;
    }
    None
}

pub(in crate::cli) fn manifest_field(raw: &str, key: bool) -> Option<(Cow<'_, str>, &str)> {
    let s = raw.trim_start();
    if s.starts_with(['"', '\'']) {
        if key && multiline(s) { return None; }
        return quoted(s, Read::Decode);
    }
    let end = s.find(|c| c == '#' || (key && c == '=')).unwrap_or(s.len());
    Some((s[..end].trim_end().into(), &s[end..]))
}

// Only for detecting workspace declarations after parsing a malformed ancestor failed.
// Match the package reader's single-line unquoting, including its NUL check.
pub(in crate::cli) fn quoted_key_hint(s: &str) -> Option<(Cow<'_, str>, &str)> {
    if !s.starts_with(['"', '\'']) { return None; }
    quoted(s, Read::Hint).filter(|(key, _)| !key.contains('\0'))
}

// Opaque TOML values need syntax checks without decoding a path or a package name.
pub(in crate::cli) fn quoted_tail(s: &str) -> Option<&str> {
    quoted(s, Read::Scan).map(|(_, tail)| tail)
}

pub(super) struct Outside<'a> {
    text: &'a str,
    at: usize,
    invalid: bool,
}

pub(super) fn outside_strings(text: &str) -> Outside<'_> {
    Outside { text, at: 0, invalid: false }
}

impl Iterator for Outside<'_> {
    type Item = (usize, u8);

    fn next(&mut self) -> Option<Self::Item> {
        while let Some(&b) = self.text.as_bytes().get(self.at) {
            let i = self.at;
            if !matches!(b, b'\'' | b'"') {
                self.at += 1;
                return Some((i, b));
            }
            let Some(rest) = quoted_tail(&self.text[i..]) else {
                self.invalid = true;
                self.at = self.text.len();
                return None;
            };
            self.at = self.text.len() - rest.len();
        }
        None
    }
}

// Preserve physical line breaks inside strings. Strip comments only outside them.
pub(in crate::cli) fn fields(text: &str) -> impl Iterator<Item = &str> {
    scan_fields(text, false)
}

// Validate bytes that would otherwise disappear when stripping comments and whitespace.
pub(in crate::cli) fn toml_fields(text: &str) -> Option<impl Iterator<Item = &str>> {
    let bytes = text.as_bytes();
    for (i, &b) in bytes.iter().enumerate() {
        if matches!(b, 0..=8 | 11..=12 | 14..=31 | 127)
            || (b == b'\r' && bytes.get(i + 1) != Some(&b'\n')) { return None; }
    }
    Some(scan_fields(text, true))
}

fn scan_fields(mut text: &str, strict: bool) -> impl Iterator<Item = &str> {
    std::iter::from_fn(move || {
        while !text.is_empty() {
            let mut tokens = outside_strings(text);
            let stop = tokens.find(|&(_, b)| matches!(b, b'#' | b'\n') || (strict && !b.is_ascii()));
            let end = stop.map_or(text.len(), |(i, _)| i);
            if tokens.invalid || stop.is_some_and(|(_, b)| !b.is_ascii()) {
                // An empty field is a syntax error. Stop before reading any later tables.
                text = "";
                return Some("");
            }
            let field = text[..end].trim();
            text = text[end..].split_once('\n').map_or("", |(_, rest)| rest);
            if !field.is_empty() { return Some(field); }
        }
        None
    })
}
