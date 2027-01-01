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

fn starts_line(source: &SourceFile, token: &Token) -> bool {
    let (line, col) = source.line_byte_col(token.span.start);
    source.line_text(line).get(..col - 1).is_some_and(|s| s.trim_matches([' ', '\t']).is_empty())
}

fn gap<'a>(source: &'a SourceFile, colon: Span, first: &Token) -> Option<&'a str> {
    let old = source.src.get(colon.end as usize..first.span.start as usize)?;
    matches!(old.trim_matches([' ', '\t']), "\n" | "\r\n").then_some(old)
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

    // A statement after either arm could discard the result or attach to it.
    // Anchor at the same else from both diagnostics, including a partly inline pair.
    fn literal_pair(&self, source: &SourceFile, header: usize, start: usize) -> Option<()> {
        let t = self.tokens;
        let mid = if t[header].kind == TokKind::Else { header } else { self.pos };
        if mid < 3 || t.get(mid)?.kind != TokKind::Else { return None; }
        let line = |i: usize| source.line_number(t[i].span.start);
        let left = mid - 2 - usize::from(t[mid - 2].kind == TokKind::Minus);
        let right = mid + 1;
        let end = mid + 3 + usize::from(t.get(mid + 2)?.kind == TokKind::Minus);
        if t.get(end)?.kind != TokKind::RBrace || line(mid) != line(right) { return None; }

        let row = line(left);
        let mut head = left;
        while head > 0 && line(head - 1) == row {
            head -= 1;
            match t[head].kind {
                TokKind::If => break,
                TokKind::Colon | TokKind::Semi | TokKind::Else | TokKind::Elif => return None,
                _ => {}
            }
        }
        // A split 'else if' leaves an ambiguous branch boundary.
        if head == 0 || t[head - 1].kind == TokKind::Else { return None; }
        let anchor = indent(source, &t[mid]);
        if head + 1 >= left || t[head].kind != TokKind::If || indent(source, &t[head]) != anchor
            || indent(source, &t[end]) > anchor
        {
            return None;
        }
        if !((header == head && start == left + 1 && self.pos == mid)
            || (header == mid && start == right + 1 && self.pos == end)) { return None; }
        for (h, at, next) in [(head, left, mid), (mid, right, end)] {
            if !starts_line(source, &t[h])
                || t[at].kind != TokKind::Colon || line(next) != line(next - 1) + 1
                || line(at + 1) != line(next - 1)
            {
                return None;
            }
            match next - at {
                2 if matches!(t[at + 1].kind, TokKind::Int(_) | TokKind::True | TokKind::False | TokKind::None) => {}
                3 if t[at + 1].kind == TokKind::Minus && matches!(t[at + 2].kind, TokKind::Int(_)) => {}
                _ => return None,
            }
            if line(at + 1) != line(at) {
                if indent(source, &t[at + 1]) <= anchor { return None; }
                gap(source, t[at].span, &t[at + 1])?;
            }
        }
        Some(())
    }

    // Only flatten a single standalone call. A following operator or
    // delimiter can bind to that call across the suppressed newline.
    fn loop_call(&self, source: &SourceFile, header: usize, colon: Span) -> bool {
        use TokKind::*;
        let head = &self.tokens[header];
        let row = source.line_number(colon.start);
        if !starts_line(source, head) || source.line_number(head.span.start) != row { return false; }
        let Some(first) = self.tokens.get(self.pos) else { return false };
        let anchor = indent(source, head);
        if !matches!(first.kind, Ident(_)) || indent(source, first) <= anchor { return false; }
        let mut depth = 0;
        let mut prev = first;
        for (i, token) in self.tokens.iter().enumerate().skip(self.pos + 1) {
            if source.line_number(token.span.start) != row + 1 { return false; }
            let Some(space) = source.src.get(prev.span.end as usize..token.span.start as usize) else { return false };
            if !space.trim_matches([' ', '\t']).is_empty() { return false; }
            match (&prev.kind, &token.kind) {
                (Ident(_), Dot) | (Dot, Ident(_)) => {}
                (Ident(_), LParen) if space.is_empty() => depth += 1,
                (LParen | Comma, Ident(_) | Int(_) | True | False | None) => {}
                (Ident(_) | Int(_) | True | False | None | RParen, Comma) if depth > 0 => {}
                (LParen | Ident(_) | Int(_) | True | False | None | RParen, RParen) if depth > 0 => {
                    depth -= 1;
                    if depth == 0 {
                        let Some(next) = self.tokens[i + 1..].iter().find(|t| t.kind != Newline) else { return false };
                        return gap(source, token.span, next).is_some() && match next.kind {
                            RBrace => indent(source, next) <= anchor,
                            Ident(_) | Return | If | For | While | Fail => indent(source, next) == anchor,
                            _ => false,
                        };
                    }
                }
                _ => return false,
            }
            prev = token;
        }
        false
    }

    // Only the full file has reliable offsets for a whitespace edit.
    fn inline_branch(&self, header: usize, colon: Span, start: usize, hard: bool) -> Option<Fix> {
        let source = self.source?;
        if self.tokens.last()?.span.start as usize != source.src.len() { return None; }
        if matches!(self.tokens[header].kind, TokKind::For | TokKind::While) {
            let old = gap(source, colon, self.tokens.get(start)?)?;
            return self.loop_call(source, header, colon)
                .then(|| Fix { line: 0, at: colon.end as usize, old: old.into(), new: " ".into() });
        }
        let body = &self.tokens[start..self.pos];
        let first = body.first()?;
        let old = gap(source, colon, first)?;
        if first.kind == TokKind::Return {
            if self.tokens[header].kind == TokKind::Else { return None; }
            let last = body.last()?;
            match body.len() {
                2 if matches!(last.kind, TokKind::Int(_) | TokKind::Ident(_) | TokKind::True | TokKind::False | TokKind::None) => {}
                3 if body[1].kind == TokKind::Minus && matches!(last.kind, TokKind::Int(_)) => {}
                _ => return None,
            }
            let next = self.tokens[self.pos..].iter().find(|t| t.kind != TokKind::Newline)?;
            let head = &self.tokens[header];
            if !starts_line(source, head)
                || !matches!(next.kind, TokKind::RBrace | TokKind::If | TokKind::Elif | TokKind::Else | TokKind::Return
                    | TokKind::Fail | TokKind::Break | TokKind::Continue | TokKind::Int(_) | TokKind::Ident(_))
                || indent(source, next) > indent(source, head)
                || source.line_number(last.span.end) != source.line_number(colon.start) + 1
                || source.line_number(next.span.start) <= source.line_number(last.span.end)
            {
                return None;
            }
        } else {
            if hard { return None; }
            self.literal_pair(source, header, start)?;
        }
        Some(Fix { line: 0, at: colon.end as usize, old: old.into(), new: " ".into() })
    }

    pub(super) fn recover_rejected_branch(&mut self, opts: FrameOpts, colon: Span, hard: bool) {
        if let Some(header) = opts.branch_header
            && matches!(self.tokens[header].kind, TokKind::For | TokKind::While)
        {
            let fix = if self.brace_depth == 0 { None } else { self.inline_branch(header, colon, self.pos, hard) };
            if hard && fix.is_none() {
                self.emit_missing_indent(false, false);
            } else {
                self.emit_braced_indent(if hard { "E016" } else { "E010" }, colon, false, fix);
            }
            return;
        }
        let missing = hard && (self.brace_depth == 0 || !opts.if_branch);
        if missing {
            self.emit_missing_indent(opts.if_branch, opts.val_block);
        }
        if self.brace_depth == 0 { return; }
        let start = self.pos;
        self.skip_rejected_branch(opts.branch_header);
        if !missing {
            let fix = opts.branch_header.filter(|_| !opts.val_block)
                .and_then(|header| self.inline_branch(header, colon, start, hard));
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
