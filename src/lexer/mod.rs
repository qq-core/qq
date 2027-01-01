mod literal;
pub mod token;

pub(crate) use literal::{interpolation_token_end, scan_interpolation};
pub use token::{TokKind, Token};

use crate::span::{DiagBag, FileId, Span};
use token::{keyword_or_ident_at, match_punct, prev_allows_qlbrack};

pub(crate) fn is_ident_byte(b: u8) -> bool { b.is_ascii_alphanumeric() || b == b'_' }

struct Lexer<'a> {
    file: FileId,
    base: usize,
    src: &'a str,
    bytes: &'a [u8],
    i: usize,
    out: Vec<Token>,
    indents: Vec<usize>,
    paren_depth: usize,
    brace_depth: usize,
    at_line_start: bool,
    saw_ws: bool,
    saw_nl: bool,
    interpolation: bool,
    diags: &'a mut DiagBag,
}

pub fn lex(file: FileId, src: &str, diags: &mut DiagBag) -> Vec<Token> {
    if src.starts_with('\u{feff}') {
        diags.error("E006", Span::new(file, 0, 3), "remove the UTF-8 byte order mark (BOM)");
    } else if let Some((i, _)) = src.match_indices('\r').find(|(i, _)| src.as_bytes().get(i + 1) != Some(&b'\n')) {
        diags.error("E006", Span::new(file, i, i + 1), "bare carriage return (CR), use LF or CRLF");
    } else {
        return lex_input(file, src, 0, false, diags);
    }
    lex_input(file, "", src.len(), false, diags)
}

/// F-string expressions and their format tails use the legacy literal rules.
pub(crate) fn lex_at(file: FileId, src: &str, base: usize, diags: &mut DiagBag) -> Vec<Token> {
    lex_input(file, src, base, true, diags)
}

pub(crate) fn escaped_whitespace(c: u8) -> Option<u8> {
    match c {
        b'n' => Some(b'\n'),
        b'r' => Some(b'\r'),
        b't' => Some(b'\t'),
        b'v' => Some(b'\x0b'),
        b'f' => Some(b'\x0c'),
        _ => None,
    }
}

fn lex_input(file: FileId, src: &str, base: usize, interpolation: bool, diags: &mut DiagBag) -> Vec<Token> {
    let mut lx = Lexer {
        file,
        base,
        src,
        bytes: src.as_bytes(),
        i: 0,
        out: Vec::with_capacity(src.len() / 3 + 16),
        indents: vec![0],
        paren_depth: 0,
        brace_depth: 0,
        at_line_start: true,
        saw_ws: false,
        saw_nl: false,
        interpolation,
        diags,
    };
    lx.run();
    lx.out
}

impl Lexer<'_> {
    fn span(&self, start: usize, end: usize) -> Span {
        Span::new(self.file, self.base + start, self.base + end)
    }

    fn byte(&self, idx: usize) -> u8 {
        self.bytes.get(idx).copied().unwrap_or(0)
    }

    fn push(&mut self, kind: TokKind, start: usize, end: usize) {
        self.saw_nl = false;
        self.out.push(Token { kind, span: self.span(start, end), ..token::EOF_TOKEN });
    }

    fn push_tok(&mut self, kind: TokKind, start: usize, end: usize) {
        let (ws_before, nl_before) = (self.saw_ws, self.saw_nl);
        let grouped_eq = kind == TokKind::Eq && self.paren_depth > 0 && self.brace_depth == 0;
        self.out.push(Token { kind, span: self.span(start, end), ws_before, nl_before, grouped_eq });
        (self.saw_ws, self.saw_nl) = (false, false);
    }

    fn err(&mut self, code: &'static str, start: usize, msg: impl Into<String>) {
        self.diags.error(code, self.span(start, self.i), msg);
    }

    fn emit_newline(&mut self, start: usize, end: usize) {
        let skip = matches!(
            self.out.last().map(|t| &t.kind),
            None | Some(TokKind::Newline | TokKind::Indent | TokKind::Dedent)
        );
        if !skip {
            self.push(TokKind::Newline, start, end);
        }
    }

    // Keep the newline after a zero-argument closure head.
    fn after_logical_op(&self) -> bool {
        use TokKind::*;
        let [.., lhs, op, nl] = self.out.as_slice() else { return false };
        if nl.kind != Newline || !matches!(op.kind, AndAnd | OrOr) { return false; }
        matches!(lhs.kind, Ident(_) | Int(_) | Float(_) | Char(_) | Str(_) | FStr(_) | True | False | None
            | RParen | RBrack | RBrace | Question | Gt | Shr)
    }

    fn run(&mut self) {
        let n = self.bytes.len();
        while self.i < n {
            if self.at_line_start && self.paren_depth == 0 {
                if self.brace_depth > 0 && !self.after_logical_op() {
                    while self.i < n && matches!(self.bytes[self.i], b' ' | b'\t') {
                        self.i += 1;
                    }
                    self.at_line_start = false;
                    self.saw_ws = false;
                } else if self.handle_line_start() {
                    continue;
                }
            }
            if self.i >= n {
                break;
            }
            match self.bytes[self.i] {
                b' ' | b'\t' | b'\r' => {
                    self.saw_ws = true;
                    self.i += 1;
                }
                b'\n' => {
                    let start = self.i;
                    self.i += 1;
                    if self.paren_depth == 0 {
                        self.emit_newline(start, self.i);
                        self.at_line_start = true;
                        self.saw_ws = false;
                    } else { (self.saw_ws, self.saw_nl) = (true, true); }
                }
                b'/' if self.byte(self.i + 1) == b'/' => self.skip_comment(false),
                b'#' => self.skip_comment(true),
                b'r' if self.byte(self.i + 1) == b'"' => self.lex_raw_string(self.i + 2, 0),
                b'r' if !self.interpolation && self.byte(self.i + 1) == b'#'
                    && self.raw_hash_boundary(self.i) => self.lex_hash_raw_string(),
                b'f' if self.byte(self.i + 1) == b'"' => self.lex_fstr(),
                b'"' => self.lex_string(),
                b'\'' => self.lex_char(),
                b'0'..=b'9' => self.lex_number(),
                b'a'..=b'z' | b'A'..=b'Z' | b'_' => self.lex_ident(),
                _ => self.lex_punct(),
            }
        }
        self.emit_newline(n, n);
        while self.indents.len() > 1 {
            self.indents.pop();
            self.push(TokKind::Dedent, n, n);
        }
        self.push(TokKind::Eof, n, n);
    }

    fn is_doc_comment(&self) -> bool {
        self.bytes.get(self.i..self.i + 3) == Some(b"///") && self.byte(self.i + 3) != b'/'
    }

    /// Returns `true` if the line was blank or a regular comment-only line.
    fn handle_line_start(&mut self) -> bool {
        let n = self.bytes.len();
        let line_start = self.i;
        let (mut col, mut saw_space, mut saw_tab) = (0usize, false, false);
        while self.i < n {
            match self.bytes[self.i] {
                b' ' => {
                    saw_space = true;
                    col += 1;
                }
                b'\t' => {
                    saw_tab = true;
                    col = (col + 4) & !3;
                }
                _ => break,
            }
            self.i += 1;
        }
        if self.i >= n { return true; }
        if matches!(self.bytes[self.i], b'\r' | b'\n') {
            self.i += usize::from(self.bytes[self.i] == b'\r' && self.byte(self.i + 1) == b'\n') + 1;
            return true;
        }
        let (is_doc, hash) = (self.is_doc_comment(), self.bytes[self.i] == b'#');
        if hash || (!is_doc && self.src[self.i..].starts_with("//")) {
            self.skip_comment(hash);
            self.i += usize::from(self.i < n);
            return true;
        }
        if self.brace_depth == 0 && saw_space && saw_tab {
            self.err("E001", line_start, "mixed tabs and spaces in indentation");
        }
        let cur = *self.indents.last().unwrap_or(&0);
        // Remove the provisional newline without opening an indentation level for the operand.
        if (self.brace_depth > 0 || col > cur) && self.after_logical_op() {
            self.at_line_start = false;
            let rhs = &self.src[self.i..];
            if !is_doc && !rhs.starts_with(['{', ':']) && !rhs.starts_with("->") {
                self.out.pop();
                self.saw_ws = true;
                self.saw_nl = true;
                return false;
            }
            if self.brace_depth > 0 { return false; }
        }
        if col > cur {
            self.indents.push(col);
            self.push(TokKind::Indent, line_start, self.i);
        } else {
            while col < *self.indents.last().unwrap_or(&0) {
                self.indents.pop();
                self.push(TokKind::Dedent, line_start, self.i);
            }
            if col != *self.indents.last().unwrap_or(&0) {
                self.err("E002", line_start, "inconsistent dedent level");
            }
        }
        self.at_line_start = false;
        self.saw_ws = false;
        if is_doc {
            let start = self.i;
            self.i += 3;
            let body_start = self.i;
            self.skip_comment(false);
            let raw = self.src[body_start..self.i].trim_end_matches('\r');
            let text = raw.strip_prefix(' ').unwrap_or(raw).to_string();
            self.push(TokKind::Doc(text), start, self.i);
        }
        false
    }

    fn raw_hash_boundary(&self, at: usize) -> bool {
        at == 0 || !(is_ident_byte(self.bytes[at - 1]) || self.bytes[at - 1] == b'.')
    }

    fn skip_comment(&mut self, hash: bool) {
        if hash {
            let at = self.i;
            let raw = self.interpolation && at > 0 && self.bytes[at - 1] == b'r'
                && self.raw_hash_boundary(at - 1) && self.src[at..].trim_start_matches('#').starts_with('"');
            let hint = if raw {
                "Bind the hash-delimited raw string to a local before using it in an f-string interpolation."
            } else {
                "replace '#' with '//' to start a line comment"
            };
            self.diags.error("E006", self.span(at, at + 1), hint);
        }
        self.i += self.src[self.i..].find('\n').unwrap_or(self.bytes.len() - self.i);
    }

    fn lex_ident(&mut self) {
        let start = self.i;
        while self.i < self.bytes.len() && is_ident_byte(self.bytes[self.i]) {
            self.i += 1;
        }
        let word = &self.src[start..self.i];
        self.push_tok(keyword_or_ident_at(word, &self.bytes[self.i..]), start, self.i);
    }

    fn lex_punct(&mut self) {
        let start = self.i;
        let b = self.bytes[start];
        let allow_q = !self.saw_ws && self.out.last().is_some_and(|t| prev_allows_qlbrack(&t.kind));
        let Some((kind, len)) = match_punct(b, self.byte(start + 1), self.byte(start + 2), allow_q) else {
            let ch = self.src[start..].chars().next().unwrap_or(b as char);
            self.i += ch.len_utf8();
            self.err("E006", start, format!("unexpected character '{ch}'"));
            // The next emitted token still follows any line break.
            self.saw_ws = false;
            return;
        };
        match kind {
            TokKind::LParen | TokKind::LBrack | TokKind::QLBrack => self.paren_depth += 1,
            TokKind::RParen | TokKind::RBrack => self.paren_depth = self.paren_depth.saturating_sub(1),
            TokKind::LBrace => self.brace_depth += 1,
            TokKind::RBrace => self.brace_depth = self.brace_depth.saturating_sub(1),
            _ => {}
        }
        self.i += len;
        self.push_tok(kind, start, self.i);
    }
}
