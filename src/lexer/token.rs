use crate::span::{FileId, Span};

#[derive(Debug, Clone, PartialEq)]
pub enum TokKind {
    // Literals, identifiers, and doc comments
    Ident(String),
    Int(u64),
    Float(f64),
    Char(u8),
    Str(Vec<u8>),
    FStr(Vec<u8>),
    Doc(String),

    // Keywords
    Struct,
    Packed,
    Enum,
    Iface,
    Type,
    Const,
    Mut,
    Extern,
    Import,
    Fn,
    Pub,
    Uses,
    If,
    Elif,
    Else,
    While,
    For,
    In,
    Match,
    Return,
    Fail,
    Catch,
    Break,
    Continue,
    Defer,
    Trust,
    Use, // Contextual statement tags. Both words lex as identifiers.
    With,
    As,
    True,
    False,
    None,
    Test,

    // Multi-char operators
    EqEq,
    BangEq,
    LtEq,
    GtEq,
    AndAnd,
    OrOr,
    Shl,
    Shr,
    DotDot,
    DotDotEq,
    QDot,
    QLBrack,
    QQEq,
    QQ,
    PlusPlus,
    MinusMinus,
    PlusEq,
    MinusEq,
    StarEq,
    SlashEq,
    PctEq,
    AndEq,
    OrEq,
    CaretEq,
    ShlEq,
    ShrEq,
    ColonEq,
    MaxEq,
    MinEq,
    Arrow,
    FatArrow,

    // Single-char punctuation
    LParen,
    RParen,
    LBrack,
    RBrack,
    LBrace,
    RBrace,
    Colon,
    Semi,
    Comma,
    Dot,
    Eq,
    Bang,
    Question,
    Plus,
    Minus,
    Star,
    Slash,
    Pct,
    Amp,
    Pipe,
    Caret,
    Tilde,
    Lt,
    Gt,
    At,

    // Layout
    Newline,
    Indent,
    Dedent,
    Eof,
}

impl TokKind {
    pub(crate) fn description(&self) -> std::borrow::Cow<'static, str> {
        match self {
            TokKind::Eof => "end of file".into(),
            TokKind::Newline => "newline".into(),
            TokKind::Indent => "indentation".into(),
            TokKind::Dedent => "dedent".into(),
            TokKind::Ident(s) => format!("'{s}'").into(),
            TokKind::Int(_) => "integer".into(),
            TokKind::Float(_) => "float".into(),
            TokKind::Char(_) => "char".into(),
            TokKind::Str(_) => "string".into(),
            TokKind::FStr(_) => "f-string".into(),
            TokKind::Doc(_) => "doc comment".into(),
            TokKind::Struct => "'struct'".into(), TokKind::Packed => "'packed'".into(),
            TokKind::Enum => "'enum'".into(), TokKind::Iface => "'iface'".into(),
            TokKind::Type => "'type'".into(), TokKind::Const => "'const'".into(),
            TokKind::Mut => "'mut'".into(), TokKind::Extern => "'extern'".into(),
            TokKind::Import => "'import'".into(), TokKind::Fn => "'fn'".into(),
            TokKind::Pub => "'pub'".into(), TokKind::Uses => "'uses'".into(),
            TokKind::If => "'if'".into(), TokKind::Elif => "'elif'".into(),
            TokKind::Else => "'else'".into(), TokKind::While => "'while'".into(),
            TokKind::For => "'for'".into(), TokKind::In => "'in'".into(),
            TokKind::Match => "'match'".into(), TokKind::Return => "'return'".into(),
            TokKind::Fail => "'fail'".into(), TokKind::Catch => "'catch'".into(),
            TokKind::Break => "'break'".into(), TokKind::Continue => "'continue'".into(),
            TokKind::Defer => "'defer'".into(), TokKind::Trust => "'trust'".into(),
            TokKind::Use => "'use'".into(), TokKind::With => "'with'".into(),
            TokKind::As => "'as'".into(), TokKind::True => "'true'".into(),
            TokKind::False => "'false'".into(), TokKind::None => "'none'".into(),
            TokKind::Test => "'test'".into(),
            TokKind::EqEq => "'=='".into(), TokKind::BangEq => "'!='".into(),
            TokKind::LtEq => "'<='".into(), TokKind::GtEq => "'>='".into(),
            TokKind::AndAnd => "'&&'".into(), TokKind::OrOr => "'||'".into(),
            TokKind::Shl => "'<<'".into(), TokKind::Shr => "'>>'".into(),
            TokKind::DotDot => "'..'".into(), TokKind::DotDotEq => "'..='".into(),
            TokKind::QDot => "'?.'".into(), TokKind::QLBrack => "'?['".into(),
            TokKind::QQEq => "'??='".into(), TokKind::QQ => "'??'".into(),
            TokKind::PlusPlus => "'++'".into(), TokKind::MinusMinus => "'--'".into(),
            TokKind::PlusEq => "'+='".into(), TokKind::MinusEq => "'-='".into(),
            TokKind::StarEq => "'*='".into(), TokKind::SlashEq => "'/='".into(),
            TokKind::PctEq => "'%='".into(), TokKind::AndEq => "'&='".into(),
            TokKind::OrEq => "'|='".into(), TokKind::CaretEq => "'^='".into(),
            TokKind::ShlEq => "'<<='".into(), TokKind::ShrEq => "'>>='".into(),
            TokKind::ColonEq => "':='".into(), TokKind::MaxEq => "'max='".into(),
            TokKind::MinEq => "'min='".into(), TokKind::Arrow => "'->'".into(),
            TokKind::FatArrow => "'=>'".into(),
            TokKind::LParen => "'('".into(), TokKind::RParen => "')'".into(),
            TokKind::LBrack => "'['".into(), TokKind::RBrack => "']'".into(),
            TokKind::LBrace => "'{'".into(), TokKind::RBrace => "'}'".into(),
            TokKind::Colon => "':'".into(), TokKind::Semi => "';'".into(),
            TokKind::Comma => "','".into(), TokKind::Dot => "'.'".into(),
            TokKind::Eq => "'='".into(), TokKind::Bang => "'!'".into(),
            TokKind::Question => "'?'".into(), TokKind::Plus => "'+'".into(),
            TokKind::Minus => "'-'".into(), TokKind::Star => "'*'".into(),
            TokKind::Slash => "'/'".into(), TokKind::Pct => "'%'".into(),
            TokKind::Amp => "'&'".into(), TokKind::Pipe => "'|'".into(),
            TokKind::Caret => "'^'".into(), TokKind::Tilde => "'~'".into(),
            TokKind::Lt => "'<'".into(), TokKind::Gt => "'>'".into(),
            TokKind::At => "'@'".into(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct Token {
    pub kind: TokKind,
    pub span: Span,
    pub ws_before: bool,
    pub nl_before: bool,
}

/// Sentinel token returned when indexing past the end of a (possibly empty) token slice.
pub(crate) static EOF_TOKEN: Token = Token {
    kind: TokKind::Eof,
    span: Span {
        file: FileId(0),
        start: 0,
        end: 0,
    },
    ws_before: false,
    nl_before: false,
};

fn before_struct(rest: &[u8]) -> bool {
    let start = rest.iter().take_while(|b| matches!(b, b' ' | b'\t')).count();
    rest[start..].strip_prefix(b"struct").is_some_and(|tail| {
        !tail.first().is_some_and(|b| b.is_ascii_alphanumeric() || *b == b'_')
    })
}

pub(crate) fn keyword_or_ident(w: &str) -> TokKind {
    keyword_or_ident_at(w, &[])
}

pub(super) fn keyword_or_ident_at(w: &str, rest: &[u8]) -> TokKind {
    match w {
        "struct" => TokKind::Struct,
        "packed" if before_struct(rest) => TokKind::Packed,
        "enum" => TokKind::Enum,
        "iface" => TokKind::Iface,
        "type" => TokKind::Type,
        "const" => TokKind::Const,
        "mut" => TokKind::Mut,
        "extern" => TokKind::Extern,
        "import" => TokKind::Import,
        "fn" => TokKind::Fn,
        "pub" => TokKind::Pub,
        "uses" => TokKind::Uses,
        "if" => TokKind::If,
        "elif" => TokKind::Elif,
        "else" => TokKind::Else,
        "while" => TokKind::While,
        "for" => TokKind::For,
        "in" => TokKind::In,
        "match" => TokKind::Match,
        "return" => TokKind::Return,
        "fail" => TokKind::Fail,
        "catch" => TokKind::Catch,
        "break" => TokKind::Break,
        "continue" => TokKind::Continue,
        "defer" => TokKind::Defer,
        "trust" => TokKind::Trust,
        "as" => TokKind::As,
        "true" => TokKind::True,
        "false" => TokKind::False,
        "none" => TokKind::None,
        "test" => TokKind::Test,
        _ => TokKind::Ident(w.to_string()),
    }
}

#[test]
fn contextual_packed() {
    for rest in [b" struct".as_slice(), b"\tstruct Wire", b"  struct:"] {
        assert_eq!(keyword_or_ident_at("packed", rest), TokKind::Packed);
    }
    for rest in [b"".as_slice(), b" struct2", b" struct_", b" // struct\nstruct", b"\r\nstruct"] {
        assert_eq!(keyword_or_ident_at("packed", rest), TokKind::Ident("packed".into()));
    }
}

pub(crate) fn match_punct(
    b: u8,
    next: u8,
    next2: u8,
    allow_qlbrack: bool,
) -> Option<(TokKind, usize)> {
    Some(match (b, next, next2) {
        (b'?', b'?', b'=') => (TokKind::QQEq, 3),
        (b'<', b'<', b'=') => (TokKind::ShlEq, 3),
        (b'>', b'>', b'=') => (TokKind::ShrEq, 3),
        (b'.', b'.', b'=') => (TokKind::DotDotEq, 3),
        (b'=', b'=', _) => (TokKind::EqEq, 2),
        (b'!', b'=', _) => (TokKind::BangEq, 2),
        (b'<', b'=', _) => (TokKind::LtEq, 2),
        (b'>', b'=', _) => (TokKind::GtEq, 2),
        (b'&', b'&', _) => (TokKind::AndAnd, 2),
        (b'|', b'|', _) => (TokKind::OrOr, 2),
        (b'<', b'<', _) => (TokKind::Shl, 2),
        (b'>', b'>', _) => (TokKind::Shr, 2),
        (b'.', b'.', _) => (TokKind::DotDot, 2),
        (b'?', b'.', c) if c != b'.' => (TokKind::QDot, 2),
        (b'?', b'[', _) if allow_qlbrack => (TokKind::QLBrack, 2),
        (b'?', b'?', _) => (TokKind::QQ, 2),
        (b'+', b'+', _) => (TokKind::PlusPlus, 2),
        (b'-', b'-', _) => (TokKind::MinusMinus, 2),
        (b'+', b'=', _) => (TokKind::PlusEq, 2),
        (b'-', b'=', _) => (TokKind::MinusEq, 2),
        (b'*', b'=', _) => (TokKind::StarEq, 2),
        (b'/', b'=', _) => (TokKind::SlashEq, 2),
        (b'%', b'=', _) => (TokKind::PctEq, 2),
        (b'&', b'=', _) => (TokKind::AndEq, 2),
        (b'|', b'=', _) => (TokKind::OrEq, 2),
        (b'^', b'=', _) => (TokKind::CaretEq, 2),
        (b':', b'=', _) => (TokKind::ColonEq, 2),
        (b'-', b'>', _) => (TokKind::Arrow, 2),
        (b'=', b'>', _) => (TokKind::FatArrow, 2),
        (b'(', _, _) => (TokKind::LParen, 1),
        (b')', _, _) => (TokKind::RParen, 1),
        (b'[', _, _) => (TokKind::LBrack, 1),
        (b']', _, _) => (TokKind::RBrack, 1),
        (b'{', _, _) => (TokKind::LBrace, 1),
        (b'}', _, _) => (TokKind::RBrace, 1),
        (b':', _, _) => (TokKind::Colon, 1),
        (b';', _, _) => (TokKind::Semi, 1),
        (b',', _, _) => (TokKind::Comma, 1),
        (b'.', _, _) => (TokKind::Dot, 1),
        (b'=', _, _) => (TokKind::Eq, 1),
        (b'!', _, _) => (TokKind::Bang, 1),
        (b'?', _, _) => (TokKind::Question, 1),
        (b'+', _, _) => (TokKind::Plus, 1),
        (b'-', _, _) => (TokKind::Minus, 1),
        (b'*', _, _) => (TokKind::Star, 1),
        (b'/', _, _) => (TokKind::Slash, 1),
        (b'%', _, _) => (TokKind::Pct, 1),
        (b'&', _, _) => (TokKind::Amp, 1),
        (b'|', _, _) => (TokKind::Pipe, 1),
        (b'^', _, _) => (TokKind::Caret, 1),
        (b'~', _, _) => (TokKind::Tilde, 1),
        (b'<', _, _) => (TokKind::Lt, 1),
        (b'>', _, _) => (TokKind::Gt, 1),
        (b'@', _, _) => (TokKind::At, 1),
        _ => return None,
    })
}

pub(crate) fn prev_allows_qlbrack(k: &TokKind) -> bool {
    matches!(
        k,
        TokKind::Ident(_)
            | TokKind::RBrack
            | TokKind::RParen
            | TokKind::RBrace
            | TokKind::Str(_)
            | TokKind::Question
    )
}

pub(crate) fn hex_digit(b: u8) -> u8 {
    match b {
        b'0'..=b'9' => b - b'0',
        b'a'..=b'f' => b - b'a' + 10,
        _ => b - b'A' + 10,
    }
}
