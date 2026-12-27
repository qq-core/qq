//! Bounded queries to the host package metadata tool.

use std::collections::{BTreeMap, btree_map::Entry};
use std::io::Read;
use std::process::{Command, Stdio};

const MAX_OUTPUT: u64 = 65536;

#[derive(Clone, Copy)]
pub(super) enum Mode {
    Libs,
    Headers,
}

impl Mode {
    fn flag(self) -> &'static str {
        match self {
            Self::Libs => "--libs",
            Self::Headers => "--cflags-only-I",
        }
    }
}

enum QueryError {
    Unavailable,
    Failed,
    Io,
    Limit,
}

impl QueryError {
    fn diagnostic(self, name: &str) -> String {
        match self {
            Self::Unavailable => format!("link_pkg_config_unavailable:{name}"),
            Self::Failed => format!("link_pkg_config_failed:{name}"),
            Self::Io => "link_pkg_config_io".into(),
            Self::Limit => "link_pkg_config_limit".into(),
        }
    }
}

fn query_tool(tool: &str, name: &str, mode: Mode) -> Result<Vec<u8>, QueryError> {
    let exe = crate::backend::resolve_tool(tool).map_err(|_| QueryError::Unavailable)?;
    let mut child = Command::new(exe)
        .args([mode.flag(), name])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::null())
        .spawn()
        .map_err(|_| QueryError::Unavailable)?;
    let mut bytes = Vec::new();
    let read = child
        .stdout
        .take()
        .unwrap()
        .take(MAX_OUTPUT + 1)
        .read_to_end(&mut bytes);
    let overflow = bytes.len() as u64 > MAX_OUTPUT;
    if read.is_err() || overflow {
        let _ = child.kill();
    }
    let status = child.wait().map_err(|_| QueryError::Io)?;
    read.map_err(|_| QueryError::Io)?;
    if overflow {
        return Err(QueryError::Limit);
    }
    if !status.success() {
        return Err(QueryError::Failed);
    }
    Ok(bytes)
}

fn query(name: &str, mode: Mode) -> Result<Vec<u8>, String> {
    let result = match query_tool("pkg-config", name, mode) {
        Err(QueryError::Unavailable) => query_tool("pkgconf", name, mode),
        result => result,
    };
    result.map_err(|error| error.diagnostic(name))
}

// Decode escapes and quotes before checking UTF-8. pkgconf can escape each byte of a character.
pub(super) fn tokens(output: &[u8]) -> Result<Vec<String>, String> {
    let mut args = Vec::new();
    let mut arg = Vec::new();
    let mut quote = None;
    let mut active = false;
    let mut bytes = output.iter().copied();
    while let Some(c) = bytes.next() {
        if quote.is_none() && c.is_ascii_whitespace() {
            if active {
                args.push(std::mem::take(&mut arg));
            }
            active = false;
            continue;
        }
        active = true;
        match c {
            b'\\' if quote != Some(b'\'') => {
                arg.push(bytes.next().ok_or("link_pkg_config_quoting")?)
            }
            _ if quote == Some(c) => quote = None,
            b'"' | b'\'' if quote.is_none() => quote = Some(c),
            _ => arg.push(c),
        }
    }
    if quote.is_some() {
        return Err("link_pkg_config_quoting".into());
    }
    if active {
        args.push(arg);
    }
    args.into_iter()
        .map(|arg| String::from_utf8(arg).map_err(|_| "link_pkg_config_io".into()))
        .collect()
}

pub(super) fn cached(
    outputs: &mut BTreeMap<String, Vec<u8>>,
    name: String,
    mode: Mode,
) -> Result<&[u8], String> {
    match outputs.entry(name) {
        Entry::Occupied(entry) => Ok(entry.into_mut()),
        Entry::Vacant(entry) => {
            let flags = query(entry.key(), mode)?;
            Ok(entry.insert(flags))
        }
    }
}

#[cfg(test)]
mod tests {
    use super::tokens;

    #[test]
    fn utf8_is_validated_after_unescaping_bytes() {
        assert_eq!(
            tokens(b"-I/SDK\\ caf\\\xc3\\\xa9 -lqq").unwrap(),
            ["-I/SDK café", "-lqq"]
        );
        for output in [b"-L/SDK\\\xff".as_slice(), b"-L/SDK\\\xc3 \\\xa9"] {
            assert_eq!(tokens(output).unwrap_err(), "link_pkg_config_io");
        }
    }
}
