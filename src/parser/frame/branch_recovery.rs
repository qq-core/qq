use crate::lexer::{TokKind, Token};
use crate::span::SourceFile;

use super::Parser;

fn indent(source: &SourceFile, token: &Token) -> usize {
    let (line, col) = source.line_byte_col(token.span.start);
    let mut width = 0;
    for byte in source.line_text(line).bytes().take(col - 1) {
        match byte {
            b' ' => width += 1,
            b'\t' => width = (width + 4) & !3,
            _ => break,
        }
    }
    width
}

fn closing(kind: &TokKind) -> Option<TokKind> {
    Some(match kind {
        TokKind::LParen => TokKind::RParen,
        TokKind::LBrack | TokKind::QLBrack => TokKind::RBrack,
        TokKind::LBrace => TokKind::RBrace,
        _ => return None,
    })
}

fn is_closer(kind: &TokKind) -> bool {
    matches!(kind, TokKind::RParen | TokKind::RBrack | TokKind::RBrace)
}

// An unclosed group can run into a sibling. Index pairs once so recovering
// several such groups does not repeatedly scan the rest of the file.
fn paired_closers(tokens: &[Token]) -> Vec<usize> {
    let mut matched = vec![0; tokens.len()];
    let mut opens = Vec::new();
    let mut brace = 0;
    for (i, t) in tokens.iter().enumerate() {
        if closing(&t.kind).is_some() {
            opens.push((i, brace));
            if t.kind == TokKind::LBrace {
                brace = i + 1;
            }
        } else if is_closer(&t.kind)
            && let Some((open, enclosing)) = opens.pop()
        {
            if closing(&tokens[open].kind).as_ref() == Some(&t.kind) {
                matched[open] = i;
                if t.kind == TokKind::RBrace {
                    // A brace closer points back to the surrounding brace opener, plus one.
                    matched[i] = enclosing;
                    brace = enclosing;
                }
            } else {
                opens.clear();
                brace = 0;
            }
        }
    }
    matched
}

fn enclosing_brace_closes_after(pairs: &[usize], close: usize) -> bool {
    let enclosing = pairs[close];
    enclosing != 0 && pairs[enclosing - 1] > close
}

impl Parser<'_> {
    fn branch_pairs(&mut self) -> &[usize] {
        if self.branch_pairs.is_empty() {
            self.branch_pairs = paired_closers(self.tokens);
        }
        &self.branch_pairs
    }

    fn group_continues(&mut self, source: &SourceFile, open: usize, anchor: usize) -> bool {
        let tokens = self.tokens;
        let pairs = self.branch_pairs();
        let close = pairs[open];
        if close == 0 {
            return false;
        }
        let t = &tokens[close];
        t.kind != TokKind::RBrace
            || (!t.nl_before && tokens[close - 1].kind != TokKind::Newline)
            || indent(source, t) > anchor
            || enclosing_brace_closes_after(pairs, close)
    }

    // Leave a trailing newline and the enclosing delimiter for the caller.
    pub(super) fn recover_rejected_branch(&mut self, header: Option<usize>) {
        let (Some(source), Some(header), Some(first)) =
            (self.source, header, self.tokens.get(self.pos))
        else {
            return;
        };
        if header >= self.pos
            || matches!(
                first.kind,
                TokKind::Elif
                    | TokKind::Else
                    | TokKind::Newline
                    | TokKind::Indent
                    | TokKind::Dedent
                    | TokKind::Eof
            )
        {
            return;
        }
        let anchor = indent(source, &self.tokens[header]);
        let body = indent(source, first);
        if body <= anchor {
            return;
        }

        let mut opens = Vec::<usize>::new();
        let mut end = self.pos;
        let mut outdent_ok = false;
        for (i, t) in self.tokens.iter().enumerate().skip(self.pos) {
            let k = &t.kind;
            if matches!(k, TokKind::Eof | TokKind::Indent | TokKind::Dedent) {
                break;
            }
            if *k == TokKind::Newline {
                continue;
            }
            let closer = is_closer(k);
            if closer
                && opens
                    .last()
                    .and_then(|&open| closing(&self.tokens[open].kind))
                    .as_ref()
                    != Some(k)
            {
                break;
            }
            if opens.is_empty() && matches!(k, TokKind::Comma | TokKind::Semi) {
                break;
            }
            if i != end || t.nl_before {
                let col = indent(source, t);
                if col < body {
                    let Some(&outer) = opens.first() else { break };
                    if !matches!(k, TokKind::RParen | TokKind::RBrack) {
                        // Leave an ambiguous closer to the surrounding frame.
                        if *k == TokKind::RBrace
                            && col <= anchor
                            && !enclosing_brace_closes_after(self.branch_pairs(), i)
                        {
                            break;
                        }
                        if !outdent_ok {
                            if !self.group_continues(source, outer, anchor) {
                                break;
                            }
                            outdent_ok = true;
                        }
                    }
                }
            }
            if closer {
                opens.pop();
                if opens.is_empty() {
                    outdent_ok = false;
                }
            } else if closing(k).is_some() {
                opens.push(i);
            }
            end = i + 1;
        }
        if end > self.pos {
            self.pos = end;
            self.prev_span = self.tokens[end - 1].span;
        }
    }
}
