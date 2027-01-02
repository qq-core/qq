use crate::lexer::{TokKind, Token, lex};
use crate::span::{DiagBag, FileId};
use std::cell::RefCell;
use std::collections::BTreeMap;

// Each source comes from include_str! and lives for the whole process.
// Key by address and length so repeated emissions never scan the C body.
#[track_caller]
pub(super) fn embedded_runtime(source: &'static str) -> &'static str {
    type Body = Result<&'static str, &'static str>;
    thread_local! {
        static BODIES: RefCell<BTreeMap<*const str, Body>> = const { RefCell::new(BTreeMap::new()) };
    }
    BODIES
        .with_borrow_mut(|bodies| {
            *bodies
                .entry(std::ptr::from_ref(source))
                .or_insert_with(|| raw_body(source))
        })
        .expect("invalid embedded C11 runtime")
}

fn writer(tokens: &[Token], i: usize) -> bool {
    use TokKind::{Comma, Dot, Ident, LParen, QDot, RParen};
    let [prefix @ .., name, open, arg, comma] = &tokens[..i] else {
        return false;
    };
    let mut path = prefix.iter().rev().map(|token| &token.kind);
    let writer_path = match path.next() {
        Some(QDot) => false,
        Some(Dot) => {
            matches!(path.next(), Some(Ident(module)) if module == "cgen")
                && !matches!(path.next(), Some(Dot | QDot))
        }
        _ => true,
    };
    writer_path
        && matches!(
            (&name.kind, &open.kind, &arg.kind, &comma.kind, &tokens[i + 1].kind),
            (Ident(w), LParen, Ident(g), Comma, RParen) if w == "w" && g == "g"
        )
}

fn raw_body(source: &str) -> Result<&str, &'static str> {
    let mut diags = DiagBag::default();
    let tokens = lex(FileId(0), source, &mut diags);
    if diags.has_errors() {
        return Err("could not lex the helper");
    }
    let mut body = None;
    for (i, token) in tokens.iter().enumerate() {
        let TokKind::Str(bytes) = &token.kind else {
            continue;
        };
        let span = token.span;
        let literal = &source[span.start as usize..span.end as usize];
        if !literal.starts_with('r') {
            continue;
        }
        if body.is_some() {
            return Err("multiple raw strings in one helper");
        }
        if !writer(&tokens, i) {
            return Err("expected the raw string in w(g, ...) or cgen.w(g, ...)");
        }
        // The lexer has matched the closing quotes and any hash delimiters.
        let start = literal.find('"').expect("raw string opener") + 1;
        body = Some(&literal[start..start + bytes.len()]);
    }
    body.ok_or("missing raw string in helper")
}

#[cfg(test)]
mod tests {
    use super::{embedded_runtime, raw_body};

    #[test]
    fn only_the_raw_writer_supplies_the_body() {
        let src = r###"// w(g,r"comment")
w(g, "ordinary ending in r")
cgen.w(g, r##"  'α' "quoted"#
"##  ) // trailing r"
w(g,"tail")
"###;
        assert_eq!(embedded_runtime(src), "  'α' \"quoted\"#\n");
        assert_eq!(embedded_runtime("w(g, r\"other\")"), "other");
        assert_eq!(embedded_runtime(src), "  'α' \"quoted\"#\n");
    }

    #[test]
    #[should_panic(expected = "multiple raw strings")]
    fn a_cached_prefix_does_not_hide_a_second_body() {
        let both = r#"w(g,r"one") w(g,r"two")"#;
        assert_eq!(embedded_runtime(&both[.."w(g,r\"one\")".len()]), "one");
        embedded_runtime(both);
    }

    #[test]
    fn ambiguous_or_incomplete_helpers_are_rejected() {
        for src in [
            r#"w(g,"ordinary")"#,
            r#"w(g,r"a") w(g,r"b")"#,
            r#"w(g,r"missing terminator)"#,
            r#"w(g,r"missing parenthesis""#,
            r#"other.w(g,r"foreign")"#,
            r#"other?.w(g,r"optional")"#,
            r#"other.cgen.w(g,r"nested")"#,
            r#"w(h,r"wrong generator")"#,
            r#"x = r"unused""#,
            r##"w(g,r#"wrong delimiter")"##,
        ] {
            assert!(raw_body(src).is_err(), "{src}");
        }
    }
}
