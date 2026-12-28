use super::{Lexer, TokKind, token::hex_digit};

impl Lexer<'_> {
    pub(super) fn lex_fstr(&mut self) {
        const ESCAPED_QUOTE: u8 = 1;
        let start = self.i;
        self.i += 2; // skip `f"`
        let body_start = self.i;
        let (mut depth, mut quote) = (0usize, 0u8);
        let raw = loop {
            let Some(&b) = self.bytes.get(self.i) else {
                self.err("E003", start, "unterminated f-string literal");
                break Vec::new();
            };
            if quote != 0 {
                if b == b'\\' && self.i + 1 < self.bytes.len() {
                    if quote == ESCAPED_QUOTE && self.bytes[self.i + 1] == b'"' { quote = 0; }
                    self.i += 2;
                    continue;
                }
                if quote != ESCAPED_QUOTE && b == quote { quote = 0; }
            } else if depth == 0 {
                if b == b'"' {
                    let raw = self.bytes[body_start..self.i].to_vec();
                    self.i += 1;
                    break raw;
                }
                if matches!(b, b'\n' | b'\r') {
                    self.err("E003", start, "unescaped newline in f-string literal, use '\\n' for a line break");
                    break Vec::new();
                }
                if (b == b'\\' && self.i + 1 < self.bytes.len())
                    || (matches!(b, b'{' | b'}') && self.byte(self.i + 1) == b)
                {
                    self.i += 2;
                    continue;
                }
                if b == b'{' { depth = 1; }
            } else {
                match b {
                    b'\\' if self.byte(self.i + 1) == b'"' => {
                        quote = ESCAPED_QUOTE;
                        self.i += 2;
                        continue;
                    }
                    b'"' | b'\'' => quote = b,
                    b'{' => depth += 1,
                    b'}' => depth -= 1,
                    _ => {}
                }
            }
            self.i += 1;
        };
        self.push_tok(TokKind::FStr(raw), start, self.i);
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
            b'n' => b'\n',
            b'r' => b'\r',
            b't' => b'\t',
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
