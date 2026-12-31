use super::{Parser, super::MAX_CHAIN};
use crate::lexer::{TokKind::{Bang, Catch, Colon, Dot, Fail, Ident, LBrace, LParen, Pipe, RBrace, RParen}, Token};

pub(super) fn unexpected_token_hint(p: &Parser<'_>, in_statement: bool) -> Option<&'static str> {
    // After an inline handler the dot can still belong to the successful result.
    if p.at(&Dot) && p.pos >= 2 && p.tokens[p.pos - 2].kind == Fail
        && matches!(p.tokens[p.pos - 1].kind, Ident(_)) && matches!(p.peek(1).kind, Ident(_))
        && p.peek(2).kind == LParen && !p.peek(2).ws_before
        && !p.tokens[p.pos - 1..=p.pos + 2].iter().any(|t| t.nl_before)
    {
        return Some(" (use an error tag after 'fail', as in 'fail tag(helper.value())')");
    }
    if in_statement && catch_all_after_group(p) {
        return Some(" (put the catch-all last inside 'catch { tag: ..., _: ... }')");
    }
    if in_statement && p.at(&Bang) && p.peek(5).kind == LBrace
        && let Some((tag, name)) = bound_tag(&p.tokens[p.pos + 1..p.pos + 5])
        && tag != "_" && name != "_"
    {
        return Some(" (write '!tag(name): { ... }' for a payload handler)");
    }
    mixed_catch_group(p)
}

fn catch_all_after_group(p: &Parser<'_>) -> bool {
    if p.pos < 3 || !p.at(&Bang) || !matches!(&p.peek(1).kind, Ident(name) if name == "_")
        || p.peek(2).kind != Colon || !p.previous_source_token().is_some_and(|t| t.kind == RBrace)
    { return false; }
    let mut depth = 1;
    let limit = p.pos.saturating_sub(MAX_CHAIN as usize).max(1);
    for i in (limit..p.pos - 1).rev() {
        match p.tokens[i].kind {
            RBrace => depth += 1,
            LBrace => {
                depth -= 1;
                if depth == 0 { return p.tokens[i - 1].kind == Catch; }
            }
            _ => {}
        }
    }
    false
}

fn bound_tag(tokens: &[Token]) -> Option<(&str, &str)> {
    match tokens {
        [
            Token { kind: Ident(tag), .. },
            Token { kind: LParen, ws_before: false, .. },
            Token { kind: Ident(name), .. },
            Token { kind: RParen, .. },
        ] => Some((tag, name)),
        _ => None,
    }
}

// Call only after the parser has rejected the colon as a delimiter.
pub(super) fn mixed_catch_group(p: &Parser<'_>) -> Option<&'static str> {
    if !p.at(&Colon) { return None; }
    let mut i = p.pos;
    let limit = i.saturating_sub(MAX_CHAIN as usize);
    let mut saw_payload = false;
    while i > limit {
        let bound = i - limit >= 4 && bound_tag(&p.tokens[i - 4..i]).is_some();
        if bound { i -= 4; }
        else if matches!(p.tokens[i - 1].kind, Ident(_)) { i -= 1; }
        else { return None; }
        if i == limit { return None; }
        match p.tokens[i - 1].kind {
            Catch if !bound && saw_payload => return Some(
                " (if these are catch tags, use separate arms when only some bind a payload, as in 'catch { end: 0, bad(n): n }')",
            ),
            Pipe => { saw_payload |= bound; i -= 1; }
            _ => return None,
        }
    }
    None
}
