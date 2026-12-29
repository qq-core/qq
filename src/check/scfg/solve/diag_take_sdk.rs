//! Check the declarations that justify a take suggestion.
use crate::ast::{Decl, ImportItems};
use super::super::is_scalar_ty;
use crate::check::safety_util::std_short_name;
use crate::check::{Checked, FnId, StructId, TyId};
use crate::lexer::{TokKind, lex_at};
use crate::sha256::Hasher;
use crate::span::{DiagBag, SourceMap, Span};

const SOURCE: &str = include_str!("../../../../selfhost/src/diag_take_sdk.qq");

fn shadowed(name: &str) -> bool {
    matches!(name, "assert" | "alloc" | "free" | "memcpy" | "memzero" | "realloc" | "clz" | "comptime_error"
        | "raw" | "vec" | "slot" | "mem" | "uint" | "byte" | "str" | "bool")
}

fn scope(c: &Checked, mid: usize) -> bool {
    let m = &c.program.modules[mid];
    // Named imports can add unrelated exports without changing a binding used in the proof.
    for import in &m.imports {
        match &import.items {
            ImportItems::None if !import.reexport => {}
            ImportItems::List(items) => {
                for (name, _) in items {
                    if shadowed(name) || m.decls.iter().any(|d| d.name_and_pkg().is_some_and(|(n, _)| n == name)) {
                        return false;
                    }
                }
            }
            _ => return false,
        }
    }
    !m.decls.iter().any(|d| d.name_and_pkg().is_some_and(|(name, _)| shadowed(name)))
}

fn edge(c: &Checked, from: usize, alias: &str, path: &str, short: &str) -> Option<usize> {
    let mods = &c.program.modules;
    let mut imports = mods[from].imports.iter()
        .filter(|i| i.alias.as_deref().or_else(|| i.path.rsplit('/').next()) == Some(alias));
    let import = imports.next()?;
    let mid = import.target?;
    (import.path == path && imports.next().is_none() && std_short_name(mods, mid) == Some(short)
        && c.lookup_module(from, alias) == Some(mid)).then_some(mid)
}

fn decl(c: &Checked, mid: usize, symbol: &str, pkg: bool) -> Option<Span> {
    let m = &c.program.modules[mid];
    let (recv, name) = symbol.split_once('.').map_or((None, symbol), |(r, n)| (Some(r), n));
    let mut items = m.decls.iter().filter(|d| {
        d.name_and_pkg().is_some_and(|(n, _)| n == name)
            && match d { Decl::Fn(f) => f.recv.as_deref() == recv, _ => recv.is_none() }
    });
    let item = items.next()?;
    if items.next().is_some() || item.name_and_pkg()?.1 != pkg { return None; }
    let span = match item {
        Decl::Fn(f) => f.span,
        Decl::Const { span, .. } | Decl::Struct { span, .. } => *span,
        _ => return None,
    };
    (span.file == m.file).then_some(span)
}

fn fingerprint(c: &Checked, sm: &SourceMap, mid: usize, symbol: &str, pkg: bool) -> Option<String> {
    let s = decl(c, mid, symbol, pkg)?;
    let start = s.start as usize;
    let source = sm.get(s.file).src.get(start..s.end as usize)?;
    // The declaration span can include the closing dedent and nearby comments.
    let mut errors = DiagBag::default();
    let tokens = lex_at(s.file, source, start, &mut errors);
    if errors.has_errors() { return None; }
    let last = tokens.iter().rfind(|t| !matches!(t.kind,
        TokKind::Eof | TokKind::Newline | TokKind::Indent | TokKind::Dedent | TokKind::Doc(_)))?;
    let mut h = Hasher::new();
    h.update(source.as_bytes().get(..last.span.end as usize - start)?);
    Some(h.finish_hex())
}

fn choice(buffer: bool, name: &str) -> Option<char> {
    Some(match (buffer, name) {
        (true, "buf_new") => 'a', (true, "buf_with_cap") => 'b', (true, "buf_from") => 'c',
        (false, "new") => 'd', (false, "with_cap") => 'e', (false, "zeros") => 'f', (false, "from") => 'g',
        _ => return None,
    })
}

pub(super) fn audited(c: &Checked, sm: &SourceMap, sid: StructId, elem: TyId, factory: FnId, close: FnId) -> Option<()> {
    let owner = c.types.structs[sid.0 as usize].module;
    let (f, close) = (&c.fns[factory.0 as usize], &c.fns[close.0 as usize]);
    if f.module != owner || f.recv.is_some() || close.module != owner || close.recv != Some(sid) { return None; }
    let mods = &c.program.modules;
    let buffer = match std_short_name(mods, owner)? { "str" => true, "vec" => false, _ => return None };
    let variant = choice(buffer, f.name.split('$').next()?)?;
    if !scope(c, owner) || (variant == 'g' && !is_scalar_ty(c, elem)) { return None; }

    let alias = if buffer { "raw" } else { "slot" };
    let raw = edge(c, owner, alias, "std/_core_unsafe", "_core_unsafe")?;
    if !scope(c, raw) { return None; }
    let vec = if buffer && variant != 'a' {
        let mid = edge(c, owner, "vec", "std/vec", "vec")?;
        if !scope(c, mid) || c.lookup_member_mod(owner, "vec", "oom") != Some(mid) { return None; }
        Some(mid)
    } else { (!buffer).then_some(owner) };

    let pins = SOURCE.split_once("r\"\n")?.1.split_once("\n\"")?.0;
    for line in pins.lines() {
        let mut fields = line.split_ascii_whitespace();
        if !fields.next()?.contains(variant) { continue; }
        let mid = match fields.next()? { "str" => owner, "vec" => vec?, "_core_unsafe" => raw, _ => return None };
        let symbol = fields.next()?;
        let pkg = fields.next()? == "+";
        let digest = fields.next()?;
        if mid == raw && c.lookup_member_mod(owner, alias, symbol) != Some(raw) { return None; }
        if fingerprint(c, sm, mid, symbol, pkg)? != digest { return None; }
    }
    Some(())
}
