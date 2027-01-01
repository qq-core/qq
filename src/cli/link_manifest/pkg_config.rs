//! Bounded queries to the host package metadata tool.

use std::collections::{BTreeMap, btree_map::Entry};
use std::io::{self, Read, Write};
use std::process::{Child, Command, Stdio};
use std::sync::mpsc;
use std::thread;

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

    fn flags_error(self, name: &str, error: String) -> String {
        format!(
            "{error}\nCheck the {} output for pkg-config package '{name}'.",
            self.flag()
        )
    }
}

enum QueryError {
    Unavailable,
    Failed,
    Io,
    Limit,
}

impl QueryError {
    fn diagnostic(self, tool: &str, name: &str, mode: Mode) -> String {
        match self {
            Self::Unavailable => format!(
                "link_pkg_config_unavailable:{name}\nInstall pkg-config or pkgconf and make it available on PATH."
            ),
            Self::Failed => format!(
                "link_pkg_config_failed:{name}\nRun `{tool} {} {name}` to see the tool's diagnostics.",
                mode.flag()
            ),
            Self::Io => "link_pkg_config_io".into(),
            Self::Limit => "link_pkg_config_limit".into(),
        }
    }
}

fn read_output(pipe: impl Read, mut output: impl Write) -> Result<(), QueryError> {
    let count =
        io::copy(&mut pipe.take(MAX_OUTPUT + 1), &mut output).map_err(|_| QueryError::Io)?;
    if count > MAX_OUTPUT {
        return Err(QueryError::Limit);
    }
    Ok(())
}

fn capture_output(child: &mut Child) -> Result<Vec<u8>, QueryError> {
    let stdout = child.stdout.take().ok_or(QueryError::Io)?;
    let stderr = child.stderr.take().ok_or(QueryError::Io)?;
    let (send, receive) = mpsc::channel();
    let send_stdout = send.clone();
    // Drain both pipes together and report a limit as soon as either reader detects it.
    // Dropping the readers' handles lets the caller reap the tool if another process still holds a pipe.
    thread::Builder::new()
        .spawn(move || {
            let mut bytes = Vec::new();
            let _ = send_stdout.send(read_output(stdout, &mut bytes).map(|()| Some(bytes)));
        })
        .map_err(|_| QueryError::Io)?;
    thread::Builder::new()
        .spawn(move || {
            let _ = send.send(read_output(stderr, io::sink()).map(|()| None));
        })
        .map_err(|_| QueryError::Io)?;
    let mut bytes = Vec::new();
    for _ in 0..2 {
        if let Some(stdout) = receive.recv().map_err(|_| QueryError::Io)?? {
            bytes = stdout;
        }
    }
    Ok(bytes)
}

fn query_tool(tool: &str, name: &str, mode: Mode) -> Result<Vec<u8>, QueryError> {
    let exe = crate::backend::resolve_tool(tool).map_err(|_| QueryError::Unavailable)?;
    let mut child = Command::new(exe)
        .args([mode.flag(), name])
        .stdin(Stdio::null())
        .stdout(Stdio::piped())
        .stderr(Stdio::piped())
        .spawn()
        .map_err(|_| QueryError::Unavailable)?;
    let read = capture_output(&mut child);
    if read.is_err() {
        let _ = child.kill();
    }
    let status = child.wait();
    let bytes = read?;
    if !status.map_err(|_| QueryError::Io)?.success() {
        return Err(QueryError::Failed);
    }
    Ok(bytes)
}

fn query(name: &str, mode: Mode) -> Result<Vec<u8>, String> {
    let (tool, result) = match query_tool("pkg-config", name, mode) {
        Err(QueryError::Unavailable) => ("pkgconf", query_tool("pkgconf", name, mode)),
        result => ("pkg-config", result),
    };
    result.map_err(|error| error.diagnostic(tool, name, mode))
}

// Decode escapes and quotes before checking UTF-8. pkgconf can escape each byte of a character.
pub(super) fn tokens(output: &[u8]) -> Result<Vec<String>, String> {
    let mut args = Vec::new();
    let mut arg = Vec::new();
    let mut quote = None;
    let mut active = false;
    let mut bytes = output.iter().copied();
    while let Some(c) = bytes.next() {
        if quote.is_none() && matches!(c, b' ' | b'\t'..=b'\r') {
            if active {
                args.push(std::mem::take(&mut arg));
            }
            active = false;
            continue;
        }
        active = true;
        match c {
            b'\\' if quote != Some(b'\'') => {
                let next = bytes.next().ok_or("link_pkg_config_quoting")?;
                if quote == Some(b'"') && !matches!(next, b'"' | b'\\' | b'$' | b'`') {
                    arg.push(c);
                }
                arg.push(next);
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

pub(super) fn scan_cached(
    outputs: &mut BTreeMap<String, Vec<u8>>,
    name: String,
    mode: Mode,
    scan: impl FnOnce(&[u8]) -> Result<(), String>,
) -> Result<(), String> {
    let scan =
        |name: &str, output: &[u8]| scan(output).map_err(|error| mode.flags_error(name, error));
    match outputs.entry(name) {
        Entry::Occupied(entry) => scan(entry.key(), entry.get()),
        Entry::Vacant(entry) => {
            let flags = query(entry.key(), mode)?;
            scan(entry.key(), &flags)?;
            entry.insert(flags);
            Ok(())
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
