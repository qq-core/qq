use super::{Parser, Span, TokKind};
use crate::lexer::is_ident_byte;

const SPACE: [char; 4] = [' ', '\t', '\r', '\n'];

// A later raw literal can supply the first matching close. Look back only
// when the parser reaches an unmatched 'else' at a statement boundary.
fn missing_quote(p: &Parser<'_>) -> Option<Span> {
    if p.brace_depth != 0 || p.peek(1).kind != TokKind::Colon || p.peek(2).kind != TokKind::Newline
        || p.peek(3).kind != TokKind::Indent { return None; }
    let mut prev = p.tokens[..p.pos].iter().rev();
    let token = prev.find(|t| !matches!(t.kind, TokKind::Newline | TokKind::RParen))?;
    if !matches!(token.kind, TokKind::Str(_)) { return None; }
    let span = token.span;
    let text = p.source?.src.get(span.start as usize..span.end as usize)?;
    let (first, rest) = text.split_once('\n')?;
    let (open, _) = first.split_once('"')?;
    let hashes = open.strip_prefix('r')?;
    if hashes.is_empty() || !hashes.bytes().all(|b| b == b'#') { return None; }
    let head = first.trim_end_matches(SPACE);
    let head = head.strip_suffix(')').unwrap_or(head).trim_end_matches(SPACE).strip_suffix(hashes)?;
    if head.ends_with('#') { return None; }
    let (branch, body) = rest.trim_start_matches(SPACE).split_once('\n')?;
    if !branch.starts_with("if ") || !branch.trim_end_matches(SPACE).ends_with(':') { return None; }
    let body = body.strip_suffix(hashes)?.strip_suffix('"')?;
    if !body.match_indices(&first[..open.len() + 1]).any(|(i, _)| {
        i == 0 || !(is_ident_byte(body.as_bytes()[i - 1]) || body.as_bytes()[i - 1] == b'.')
    }) { return None; }
    let at = span.start as usize + head.len();
    Some(Span::new(span.file, at, at + hashes.len()))
}

pub(super) fn recover_else(p: &mut Parser<'_>) -> bool {
    let Some(span) = missing_quote(p) else { return false };
    p.diags.error("E010", span,
        "this raw string includes the 'if' before 'else'. Check for a missing quote before the closing hashes");
    p.bump();
    p.parse_block();
    true
}
