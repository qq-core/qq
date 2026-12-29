use super::{Lexer, TokKind, is_ident_byte, token::hex_digit};

// Return the exclusive end of a comment or quoted token. Punctuation in either is data.
pub(crate) fn interpolation_token_end(s: &[u8], start: usize, nesting: u32) -> Option<usize> {
    let quote = s[start];
    if quote == b'/' && s.get(start + 1) == Some(&b'/') {
        let mut i = start + 2;
        while i < s.len() && s[i] != b'\n' { i += 1; }
        return Some(i);
    }
    if s.get(start + 1) == Some(&b'"') {
        let prefix = start.saturating_sub(usize::from(quote == b'\\'));
        if prefix == 0 || !is_ident_byte(s[prefix - 1]) {
            match s[prefix] {
                b'f' if nesting < crate::parser::MAX_NEST => return Some(fstr_end(s, start, nesting + 1).0),
                b'r' => {
                    // A raw body can end with a backslash even when its delimiters are escaped.
                    let body = start + 2;
                    let delim = &s[prefix + 1..body];
                    let close = s[body..].windows(delim.len()).position(|w| w == delim);
                    return Some(close.map_or(s.len(), |at| body + at + delim.len()));
                }
                _ => {}
            }
        }
    }
    quoted_end(s, start)
}

fn quoted_end(s: &[u8], start: usize) -> Option<usize> {
    let mut i = start + 1;
    let quote = s[start];
    match quote {
        b'\\' if s.get(i) == Some(&b'"') => i += 1,
        b'"' | b'\'' => {}
        _ => return None,
    }
    while i < s.len() {
        if s[i] == b'\\' && i + 1 < s.len() {
            i += 2;
            if quote == b'\\' && s[i - 1] == b'"' { break; }
        } else {
            i += 1;
            if s[i - 1] == quote { break; }
        }
    }
    Some(i)
}

// The closing brace stays with the caller. Only escaped delimiters require decoding.
pub(crate) fn scan_interpolation(s: &[u8], mut i: usize, nesting: u32) -> (usize, bool) {
    let mut depth = 0usize;
    let mut escaped = false;
    while i < s.len() {
        if let Some(end) = interpolation_token_end(s, i, nesting) {
            escaped |= s[i] == b'\\';
            i = end;
            continue;
        }
        match s[i] {
            b'{' => depth += 1,
            b'}' if depth == 0 => break,
            b'}' => depth -= 1,
            _ => {}
        }
        i += 1;
    }
    (i, escaped)
}

fn fstr_end(s: &[u8], start: usize, nesting: u32) -> (usize, bool) {
    let mut i = start + 2;
    while i < s.len() {
        let b = s[i];
        if s[start] == b'\\' {
            if b == b'\\' && s.get(i + 1) == Some(&b'"') { return (i + 2, true); }
        } else if b == b'"' { return (i + 1, true); }
        if matches!(b, b'\n' | b'\r') { break; }
        if (b == b'\\' && i + 1 < s.len()) || (matches!(b, b'{' | b'}') && s.get(i + 1) == Some(&b)) {
            i += 2;
        } else if b == b'{' {
            let (end, _) = scan_interpolation(s, i + 1, nesting);
            i = (end + 1).min(s.len());
        } else {
            i += 1;
        }
    }
    (i, false)
}

impl Lexer<'_> {
    pub(super) fn lex_fstr(&mut self) {
        let start = self.i;
        let (end, closed) = fstr_end(self.bytes, start, 0);
        self.i = end;
        let raw = if closed {
            self.bytes[start + 2..end - 1].to_vec()
        } else {
            let message = if end == self.bytes.len() {
                "unterminated f-string literal"
            } else {
                "unescaped newline in f-string literal, use '\\n' for a line break"
            };
            self.err("E003", start, message);
            Vec::new()
        };
        self.push_tok(TokKind::FStr(raw), start, end);
    }

    pub(super) fn lex_hash_raw_string(&mut self) {
        let mut quote = self.i + 2;
        while self.byte(quote) == b'#' { quote += 1; }
        if self.byte(quote) == b'"' {
            self.lex_raw_string(quote + 1, quote - self.i - 1);
        } else {
            self.lex_ident();
        }
    }

    pub(super) fn lex_raw_string(&mut self, body: usize, hashes: usize) {
        let start = self.i;
        let mut next = body;
        while let Some(off) = self.src[next..].find('"') {
            let quote = next + off;
            next = quote + 1;
            while next - quote - 1 < hashes && self.byte(next) == b'#' { next += 1; }
            if next - quote - 1 == hashes {
                self.i = next;
                return self.push_tok(TokKind::Str(self.bytes[body..quote].to_vec()), start, next);
            }
        }
        self.i = self.bytes.len();
        let message = if hashes == 0 {
            "unterminated raw string literal"
        } else {
            "unterminated raw string literal. Close with a quote and the same number of '#' characters."
        };
        self.err("E003", start, message);
        self.push_tok(TokKind::Str(self.bytes[body..].to_vec()), start, self.i);
    }

    pub(super) fn lex_string(&mut self) {
        let start = self.i;
        self.i += 1;
        let mut buf = Vec::new();
        let mut error = "unterminated string literal";
        while self.i < self.bytes.len() {
            match self.bytes[self.i] {
                b'"' => {
                    self.i += 1;
                    return self.push_tok(TokKind::Str(buf), start, self.i);
                }
                b'\n' | b'\r' => {
                    error = "unescaped newline in string literal, use '\\n' for a line break";
                    break;
                }
                b'\\' => {
                    self.i += 1;
                    if self.at_line_or_eof() { break; }
                    buf.push(self.lex_escape(start));
                }
                b => { buf.push(b); self.i += 1; }
            }
        }
        self.err("E003", start, error);
        self.push_tok(TokKind::Str(buf), start, self.i);
    }

    fn at_line_or_eof(&self) -> bool {
        self.i >= self.bytes.len() || matches!(self.bytes[self.i], b'\n' | b'\r')
    }

    pub(super) fn lex_char(&mut self) {
        let start = self.i;
        self.i += 1;
        if self.byte(self.i) == b'\'' {
            self.i += 1;
            self.err("E004", start, "empty char literal");
            self.push_tok(TokKind::Char(0), start, self.i);
            return;
        }
        let escaped = self.byte(self.i) == b'\\';
        self.i += usize::from(escaped);
        if self.at_line_or_eof() {
            self.err("E004", start, "unterminated char literal");
            self.push_tok(TokKind::Char(0), start, self.i);
            return;
        }
        let val = if escaped {
            self.lex_escape(start)
        } else {
            let ch = self.src[self.i..].chars().next().unwrap_or('\0');
            let len = ch.len_utf8();
            let v = self.bytes[self.i];
            self.i += len;
            if len > 1 {
                self.err("E004", start, "char literal must be a single ASCII byte");
                0
            } else {
                v
            }
        };
        if self.byte(self.i) == b'\'' {
            self.i += 1;
        } else {
            self.err("E004", start, "unterminated char literal");
        }
        self.push_tok(TokKind::Char(val), start, self.i);
    }

    fn lex_escape(&mut self, start: usize) -> u8 {
        let c = self.bytes[self.i];
        self.i += 1;
        match c {
            b'0' => 0,
            b'\\' => b'\\',
            b'"' => b'"',
            b'\'' => b'\'',
            b'x' => {
                if self.i + 2 <= self.bytes.len()
                    && self.bytes[self.i].is_ascii_hexdigit()
                    && self.bytes[self.i + 1].is_ascii_hexdigit()
                {
                    let v = (hex_digit(self.bytes[self.i]) << 4) | hex_digit(self.bytes[self.i + 1]);
                    self.i += 2;
                    return v;
                }
                self.err("E007", start, "invalid \\xHH escape");
                0
            }
            b'u' | b'U' => {
                self.err("E007", start,
                    "Unsupported Unicode escape. Use UTF-8 in strings or \\xHH for bytes. \
                     Double the backslash to keep the escape.");
                c
            }
            _ => {
                if let Some(byte) = super::escaped_whitespace(c) {
                    return byte;
                }
                let ch_start = self.i - 1;
                let ch = self.src[ch_start..].chars().next().unwrap_or(c as char);
                self.i = ch_start + ch.len_utf8();
                self.err("E007", start, format!("unknown escape '\\{ch}'"));
                c
            }
        }
    }

    pub(super) fn lex_number(&mut self) {
        let start = self.i;
        let radix = if self.bytes[self.i] == b'0' {
            match self.byte(self.i + 1) {
                b'x' | b'X' => 16u32,
                b'b' | b'B' => 2,
                b'o' | b'O' => 8,
                _ => 10,
            }
        } else {
            10
        };
        if radix != 10 {
            self.lex_radix_int(start, radix);
            return;
        }
        let (mut val, mut overflow) = (0u64, false);
        while self.i < self.bytes.len() {
            let c = self.bytes[self.i];
            if c == b'_' {
                self.i += 1;
            } else if c.is_ascii_digit() {
                self.i += 1;
                match val.checked_mul(10).and_then(|v| v.checked_add(u64::from(c - b'0'))) {
                    Some(next) => val = next,
                    None => overflow = true,
                }
            } else {
                break;
            }
        }
        let mut is_float = false;
        let after_dot = matches!(self.out.last().map(|t| &t.kind), Some(TokKind::Dot | TokKind::QDot));
        if !after_dot && self.byte(self.i) == b'.' && self.byte(self.i + 1).is_ascii_digit() {
            is_float = true;
            self.i += 1;
            self.eat_dec_digits();
        }
        if matches!(self.byte(self.i), b'e' | b'E') {
            let j = self.i + 1 + usize::from(matches!(self.byte(self.i + 1), b'+' | b'-'));
            if self.byte(j).is_ascii_digit() {
                is_float = true;
                self.i = j;
                self.eat_dec_digits();
            }
        }
        if is_float {
            let clean: String = self.src[start..self.i].chars().filter(|&c| c != '_').collect();
            let v = match clean.parse::<f64>() {
                Ok(v) if v.is_finite() => v,
                _ => {
                    self.err("E002", start, "invalid float literal");
                    0.0
                }
            };
            self.push_tok(TokKind::Float(v), start, self.i);
            return;
        }
        if overflow {
            self.err("E002", start, "integer literal overflows u64");
        }
        self.push_tok(TokKind::Int(val), start, self.i);
    }

    fn lex_radix_int(&mut self, start: usize, radix: u32) {
        self.i += 2;
        let (mut val, mut digits, mut invalid, mut overflow) = (0u64, 0usize, false, false);
        while self.i < self.bytes.len() {
            let c = self.bytes[self.i];
            if c == b'_' {
                self.i += 1;
                continue;
            }
            if !c.is_ascii_alphanumeric() {
                break;
            }
            self.i += 1;
            match (c as char).to_digit(radix) {
                Some(d) => {
                    digits += 1;
                    match val.checked_mul(u64::from(radix)).and_then(|v| v.checked_add(u64::from(d))) {
                        Some(next) => val = next,
                        None => overflow = true,
                    }
                }
                None => invalid = true,
            }
        }
        if invalid {
            self.err("E002", start, "invalid digit in integer literal");
        } else if digits == 0 {
            self.err("E002", start, "invalid integer literal");
        } else if overflow {
            self.err("E002", start, "integer literal overflows u64");
        }
        self.push_tok(TokKind::Int(val), start, self.i);
    }

    fn eat_dec_digits(&mut self) {
        while self.i < self.bytes.len() && (self.bytes[self.i].is_ascii_digit() || self.bytes[self.i] == b'_') {
            self.i += 1;
        }
    }
}
