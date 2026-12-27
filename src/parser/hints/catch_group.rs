use super::{Parser, super::MAX_CHAIN};
use crate::lexer::{TokKind::{Catch, Colon, Ident, LParen, Pipe, RParen}, Token};

// Call only after the parser has rejected the colon as a delimiter.
pub(super) fn mixed_catch_group(p: &Parser<'_>) -> Option<&'static str> {
    if !p.at(&Colon) { return None; }
    let mut i = p.pos;
    let limit = i.saturating_sub(MAX_CHAIN as usize);
    let mut saw_payload = false;
    while i > limit {
        let bound = i - limit >= 4 && matches!(p.tokens[i - 4..i], [
            Token { kind: Ident(_), .. },
            Token { kind: LParen, ws_before: false, .. },
            Token { kind: Ident(_), .. },
            Token { kind: RParen, .. },
        ]);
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
