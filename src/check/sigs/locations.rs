use super::SigsOpts;
use crate::span::{FileId, SourceMap, Span};

pub(super) fn signature_path<'a>(opts: &SigsOpts, sm: Option<&'a SourceMap>, file: FileId) -> Option<&'a str> {
    if !opts.lines { return None; }
    Some(&sm?.files.get(file.0 as usize)?.name)
}

// Abbreviate only a directory common to at least two displayed modules.
pub(super) fn shared_dir<'a>(mut paths: impl Iterator<Item = &'a str>) -> &'a str {
    let Some(first) = paths.next() else { return ""; };
    let Some(mut end) = first.rfind('/') else { return ""; };
    let mut shared = "";
    for path in paths {
        while !path.starts_with(&first[..=end]) {
            let Some(i) = first[..end].rfind('/') else { return ""; };
            end = i;
        }
        if end == 0 { return ""; }
        shared = &first[..=end];
    }
    shared
}

pub(super) fn end_signature(out: &mut String, opts: &SigsOpts, sm: Option<&SourceMap>, span: Span) {
    if let Some(line) = source_line(opts, sm, span) {
        use std::fmt::Write;
        let _ = write!(out, ":{line}");
    }
    out.push('\n');
}

pub(super) fn source_line(opts: &SigsOpts, sm: Option<&SourceMap>, span: Span) -> Option<usize> {
    if !opts.lines { return None; }
    let file = sm?.files.get(span.file.0 as usize)?;
    Some(file.line_number(span.start))
}
