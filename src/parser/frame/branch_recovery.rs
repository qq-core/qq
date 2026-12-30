use crate::lexer::{TokKind, Token};
use crate::span::{Fix, SourceFile, Span};

use super::{FrameOpts, Parser};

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

    // Join only a complete, simple return on the next line. The full-file end
    // excludes interpolation token streams with their own source offsets.
    fn inline_return(&self, header: usize, colon: Span, start: usize) -> Option<Fix> {
        let source = self.source?;
        let body = &self.tokens[start..self.pos];
        let first = body.first()?;
        let last = body.last()?;
        if first.kind != TokKind::Return || self.tokens.last()?.span.start as usize != source.src.len() {
            return None;
        }
        match body.len() {
            2 if matches!(last.kind, TokKind::Int(_) | TokKind::Ident(_) | TokKind::True | TokKind::False | TokKind::None) => {}
            3 if body[1].kind == TokKind::Minus && matches!(last.kind, TokKind::Int(_)) => {}
            _ => return None,
        }
        let next = self.tokens[self.pos..].iter().find(|t| t.kind != TokKind::Newline)?;
        let head = &self.tokens[header];
        let (line, col) = source.line_byte_col(head.span.start);
        if !source.line_text(line).get(..col - 1)?.trim_matches([' ', '\t']).is_empty()
            || !matches!(next.kind, TokKind::RBrace | TokKind::If | TokKind::Elif | TokKind::Else | TokKind::Return
                | TokKind::Fail | TokKind::Break | TokKind::Continue | TokKind::Int(_) | TokKind::Ident(_))
            || indent(source, next) > indent(source, head)
            || source.line_number(last.span.end) != source.line_number(colon.start) + 1
            || source.line_number(next.span.start) <= source.line_number(last.span.end)
        {
            return None;
        }
        let at = colon.end as usize;
        let old = source.src.get(at..first.span.start as usize)?;
        if !matches!(old.trim_matches([' ', '\t']), "\n" | "\r\n") { return None; }
        Some(Fix { line: 0, at, old: old.into(), new: " ".into() })
    }

    pub(super) fn recover_rejected_branch(&mut self, opts: FrameOpts, colon: Span, hard: bool) {
        let missing = hard && (self.brace_depth == 0 || !opts.if_branch);
        if missing {
            self.emit_missing_indent(opts.if_branch, opts.val_block);
        }
        if self.brace_depth == 0 { return; }
        let start = self.pos;
        self.skip_rejected_branch(opts.branch_header);
        if !missing {
            let fix = opts.branch_header.filter(|_| opts.if_branch && !opts.val_block)
                .and_then(|header| self.inline_return(header, colon, start));
            self.emit_braced_indent(if hard { "E016" } else { "E010" }, colon, opts.if_branch, fix);
        }
    }

    // Leave a trailing newline and the enclosing delimiter for the caller.
    fn skip_rejected_branch(&mut self, header: Option<usize>) {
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
