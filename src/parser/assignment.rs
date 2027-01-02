use crate::ast::{AssignOp, Expr, ExprId, Stmt, StmtId, TypeExpr};
use crate::lexer::TokKind;
use crate::span::{Fix, Span};
use crate::types::is_scalar_type_name;

use super::{MAX_NEST, Parser};

impl Parser<'_> {
    pub(super) fn parse_use(&mut self, start: Span) -> StmtId {
        self.bump();
        let mut i = 1;
        while self.peek(i).kind == TokKind::Dot && !self.peek(i).nl_before
            && matches!(self.peek(i + 1).kind, TokKind::Ident(_)) && !self.peek(i + 1).nl_before { i += 2; }
        let tail = self.peek(i);
        if !self.cur().nl_before && tail.kind == TokKind::LParen && !tail.ws_before && !tail.nl_before {
            self.diags.error("E010", start, "resource binding needs a name. Write 'use name = expression'");
            let value = self.parse_assigned_value();
            return self.stmt(Stmt::Expr(value), start);
        }
        if let Some(stmt) = self.try_parse_unpack(start, true) { return stmt; }
        let (name, _) = self.expect_ident("variable name");
        if !self.eat(&TokKind::Eq) {
            let mark = self.save();
            let annotation = self.cur().span;
            if self.depth < MAX_NEST / 2 && self.parse_same_line_annotation(true).is_some() {
                self.diags.error("E010", annotation,
                    "'use name = value' infers its type. For a record, write 'use name = Type{field=value}'");
            } else {
                self.restore(mark);
                self.expect(&TokKind::Eq, "`=`");
            }
        }
        let value = self.parse_assigned_value();
        self.stmt(Stmt::UseBind { name, value }, start)
    }

    // Inline arms and nested returns leave commas for the enclosing call or arm list.
    pub(super) fn statement_comma(&mut self, before: usize, recover_line: bool) {
        let here = self.cur().span;
        let reported = self.diags.items.last().is_some_and(|d| d.code == "E010" && d.span == here);
        if reported || self.unpack_comma(before) {
            // A comma inside a broken index has already received its delimiter error.
            // Skip the rest of this list, leaving the next statement or closing brace.
            while !self.at_stmt_end() {
                if let Some(n) = self.after_brace(0) {
                    self.pos += n;
                    self.prev_span = self.tokens[self.pos - 1].span;
                } else { self.bump(); }
            }
        } else {
            self.diags.error("E010", here, "unexpected ',' after a statement. Use separate lines for statements or parentheses for a tuple, as in 'return (a, b)'");
            if recover_line { self.recover_line(); } else { self.bump(); }
        }
    }

    fn unpack_comma(&mut self, before: usize) -> bool {
        let Some((Stmt::Unpack { names, value, .. }, span)) = self.arena.stmts.last() else { return false };
        let ends = |i| matches!(self.peek(i).kind, TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::RBrace | TokKind::Eof);
        if before >= self.pos || self.tokens[before].span.file != span.file || self.tokens[before].span.start != span.start
            || matches!(self.arena.get_expr(*value).0, Expr::StructLit { ty: Some(TypeExpr::Tuple(_)), .. })
            || ends(1) || matches!(self.peek(2).kind, TokKind::Eq | TokKind::ColonEq) {
            return false;
        }
        let msg = "put multiple values in parentheses, as in 'a,b=(b,a)'";
        let Some(first) = self.previous_source_token() else { return false };
        let last = self.peek(1);
        // Only rewrite an exact swap. Other operands can contain nested lists.
        if let [a, b] = names.as_slice() && a != b && a != "_" && b != "_"
            && self.pos == before + 5 && matches!(&first.kind, TokKind::Ident(s) if s == b)
            && matches!(&last.kind, TokKind::Ident(s) if s == a) && ends(2)
            && first.span.end == self.cur().span.start && self.cur().span.end == last.span.start {
            let old = format!("{b},{a}");
            let fix = Fix { line: 0, at: first.span.start as usize, new: format!("({old})"), old };
            self.diags.error_fix("E010", self.cur().span, msg, fix);
        } else {
            self.diags.error("E010", self.cur().span, msg);
        }
        true
    }

    fn spaced_product(&self, star: usize) -> bool {
        self.tokens[star].kind == TokKind::Star
            && self.tokens.get(star + 1).is_some_and(|t| t.ws_before && t.kind != TokKind::Const)
    }

    // Follow result positions only. A call can give a record argument its own type.
    fn record_tail(&self, body: &[StmtId]) -> bool {
        let Some(&last) = body.last() else { return false };
        match self.arena.get_stmt(last).0 {
            Stmt::Expr(id) | Stmt::Return(Some(id)) => self.record_value(*id),
            Stmt::If { then_body, elifs, else_body, .. } => self.record_if(then_body, elifs, else_body),
            Stmt::Match { arms, .. } => arms.iter().any(|a| self.record_tail(&a.body)),
            Stmt::Trust { body, .. } => self.record_tail(body),
            _ => false,
        }
    }

    fn record_if(&self, yes: &[StmtId], elifs: &[(Option<String>, ExprId, Vec<StmtId>)], no: &[StmtId]) -> bool {
        self.record_tail(yes) || self.record_tail(no) || elifs.iter().any(|(_, _, b)| self.record_tail(b))
    }

    fn record_value(&self, id: ExprId) -> bool {
        match self.arena.get_expr(id).0 {
            Expr::StructLit { ty: None, .. } => true,
            Expr::IfExpr { then_body, elifs, else_body, .. } => self.record_if(then_body, elifs, else_body),
            Expr::MatchExpr { arms, .. } => arms.iter().any(|a| self.record_tail(&a.body)),
            Expr::Trust { body, .. } => self.record_tail(body),
            Expr::Field { base, .. } => self.record_value(*base),
            Expr::Binary { lhs, rhs, .. } => self.record_value(*lhs) || self.record_value(*rhs),
            Expr::Catch { arms, .. } => arms.iter().any(|a| self.record_tail(&a.body)),
            _ => false,
        }
    }

    // Reuse the parsed fields. A trailing comma still signals a record.
    pub(super) fn single_result(&self, colon: usize, id: StmtId) -> bool {
        let Stmt::Expr(e) = self.arena.get_stmt(id).0 else { return false };
        let Expr::StructLit { ty: None, fields } = self.arena.get_expr(*e).0 else { return false };
        if fields.len() != 1 || fields[0].name.is_some() { return false; }
        let mut i = self.pos - 2;
        while matches!(self.tokens[i].kind, TokKind::Newline | TokKind::Semi | TokKind::Doc(_)) { i -= 1; }
        if self.tokens[i].kind == TokKind::Comma || self.record_value(fields[0].value) { return false; }
        let mut first = colon + 2;
        while matches!(self.tokens[first].kind, TokKind::Newline | TokKind::Semi | TokKind::Doc(_)) { first += 1; }
        // A statement may end before a postfix call or a trailing subtraction.
        let head = &self.tokens[first].kind;
        let value = self.arena.get_expr(fields[0].value).0;
        match head {
            TokKind::If if !matches!(value, Expr::IfExpr { .. }) => return false,
            TokKind::Match if !matches!(value, Expr::MatchExpr { .. }) => return false,
            TokKind::Trust => return false,
            TokKind::Ident(_) if self.tokens[first + 1].ws_before && !self.spaced_product(first + 1)
                && self.starts_type_at(first + 1) => return false,
            _ => {}
        }
        // Layout and optional guard rules change on entering statement blocks.
        let branch = matches!(head, TokKind::If | TokKind::Match);
        !self.tokens[first..=i].windows(2).any(|w| match w[0].kind {
            TokKind::Colon => w[1].nl_before || w[1].kind == TokKind::Newline,
            TokKind::Else => branch && w[1].kind != TokKind::Colon,
            _ => false,
        })
    }

    // A method may inherit a scalar spelling from a receiver declared later.
    fn inherits_scalar(&mut self, receiver: &str, ty: &str) -> bool {
        self.scalar_receivers.get_or_insert_with(|| {
            let mut pairs = Vec::new();
            for (i, head) in self.tokens.windows(3).enumerate() {
                if !matches!(head[0].kind, TokKind::Struct | TokKind::Packed | TokKind::Enum) { continue; }
                let (TokKind::Ident(recv), TokKind::Lt) = (&head[1].kind, &head[2].kind) else { continue };
                for param in &self.tokens[i + 3..] {
                    match &param.kind {
                        TokKind::Ident(n) if is_scalar_type_name(n) => pairs.push((recv.as_str(), n.as_str())),
                        TokKind::Ident(_) | TokKind::Comma | TokKind::Newline | TokKind::Doc(_) => {}
                        _ => break,
                    }
                }
            }
            pairs
        }).contains(&(receiver, ty))
    }

    // Only disambiguate a complete function body when its result rules out a record.
    pub(super) fn typed_body_start(&mut self, ret: Option<&TypeExpr>, receiver: Option<&str>) -> Option<usize> {
        if !self.at(&TokKind::Colon) || self.peek(1).kind != TokKind::LBrace { return None; }
        let scalar = match ret {
            Some(TypeExpr::Named(n)) if is_scalar_type_name(n) => Some(n),
            Some(TypeExpr::Void) => None,
            _ => return None,
        };
        let end = self.after_brace(1)?;
        if !matches!(self.peek(end).kind, TokKind::Newline | TokKind::Semi | TokKind::Eof) { return None; }
        let mut i = 2;
        while matches!(self.peek(i).kind, TokKind::Newline | TokKind::Semi | TokKind::Doc(_)) { i += 1; }
        if matches!(&self.peek(i).kind, TokKind::Ident(n) if matches!(n.as_str(), "with" | "use" | "req" | "ens")) { return None; }
        if let (Some(recv), Some(n)) = (receiver, scalar) && self.inherits_scalar(recv, n) { return None; }
        Some(i)
    }

    pub(super) fn starts_local(&self, mut i: usize) -> bool {
        let TokKind::Ident(name) = &self.peek(i).kind else { return false };
        let ty = self.peek(i + 1);
        i += 2;
        if ty.kind == TokKind::Eq {
            // A separate statement must start with this local, outside argument lists.
            let (mut depth, mut used) = (0usize, false);
            while self.peek(i).kind != TokKind::RBrace {
                match &self.peek(i).kind {
                    TokKind::Eq if self.word_assignment(i - 1).is_none() => return false,
                    TokKind::Eof | TokKind::LBrace | TokKind::Comma | TokKind::Colon | TokKind::Catch => return false,
                    TokKind::LParen | TokKind::LBrack => depth += 1,
                    TokKind::RParen | TokKind::RBrack => {
                        if depth == 0 { return false; }
                        depth -= 1;
                    }
                    TokKind::Semi | TokKind::Newline if depth == 0 => {
                        used |= matches!(self.peek(i - 1).kind, TokKind::Ident(_) | TokKind::Int(_)
                            | TokKind::Float(_) | TokKind::Char(_) | TokKind::Str(_) | TokKind::True
                            | TokKind::False | TokKind::RParen | TokKind::RBrack)
                            && matches!(&self.peek(i + 1).kind, TokKind::Ident(n) if n == name);
                    }
                    _ => {}
                }
                i += 1;
            }
            return used && depth == 0;
        }
        if !matches!(&ty.kind, TokKind::Ident(s) if ty.ws_before && is_scalar_type_name(s)) { return false; }
        if self.peek(i).kind == TokKind::LBrack && !self.peek(i).ws_before {
            if !matches!(self.peek(i + 1).kind, TokKind::Int(_) | TokKind::Ident(_))
                || self.peek(i + 2).kind != TokKind::RBrack { return false; }
            i += 3;
        }
        matches!(self.peek(i).kind, TokKind::Semi | TokKind::Newline | TokKind::Eq)
    }

    // The parser has matched a list of names. Keep the spelling and spacing between them.
    fn unpack_parens(&self, open: usize) -> Option<Fix> {
        let file = self.source?;
        let tokens = &self.tokens[open..self.pos];
        let start = tokens[0].span.start;
        let end = tokens[tokens.len() - 2].span.end as usize;
        if self.tokens.last()?.span.start as usize != file.src.len() { return None; }
        let (line, col) = file.line_byte_col(start);
        if !file.line_text(line).get(..col - 1)?.trim_matches([' ', '\t']).is_empty() { return None; }
        for pair in tokens.windows(2) {
            let gap = file.src.get(pair[0].span.end as usize..pair[1].span.start as usize)?;
            if !gap.trim_matches([' ', '\t']).is_empty() { return None; }
        }
        let at = start as usize;
        let old = file.src.get(at..end)?;
        let new = old.strip_prefix('(')?.strip_suffix(')')?.trim_matches([' ', '\t']);
        Some(Fix { line: 0, at, old: old.into(), new: new.into() })
    }

    pub(super) fn try_parse_unpack(&mut self, start: Span, from_use: bool) -> Option<StmtId> {
        let parens = match self.cur().kind {
            TokKind::Ident(_) if self.peek(1).kind == TokKind::Comma => false,
            TokKind::LParen if !from_use => {
                let mut off = 1;
                while matches!(self.peek(off).kind, TokKind::Ident(_))
                    && self.peek(off + 1).kind == TokKind::Comma { off += 2; }
                if off == 1 || !matches!(self.peek(off).kind, TokKind::Ident(_))
                    || self.peek(off + 1).kind != TokKind::RParen
                    || !matches!(self.peek(off + 2).kind, TokKind::Eq | TokKind::ColonEq) { return None; }
                true
            }
            _ => return None,
        };
        let mark = self.save();
        if parens { self.bump(); }
        let mut names = Vec::new();
        while self.at_ident() {
            names.push(self.expect_ident("variable name").0);
            if !self.eat(&TokKind::Comma) { break; }
            if (from_use || parens) && !self.at_ident() { self.restore(mark); return None; }
        }
        if names.len() >= 2 && (!parens || self.eat(&TokKind::RParen)) && (self.eat(&TokKind::Eq) || self.eat(&TokKind::ColonEq)) {
            if from_use {
                self.diags.error("E010", start, "'use' binds one name. Remove 'use' to destructure multiple values.");
            } else if parens {
                let msg = "write tuple bindings without parentheses, as in 'a, b = value'";
                if let Some(fix) = self.unpack_parens(mark.pos) {
                    self.diags.error_fix("E010", start, msg, fix);
                } else {
                    self.diags.error("E010", start, msg);
                }
            }
            let value = if self.at(&TokKind::Comma) {
                let here = self.cur().span;
                self.diags.error("E010", here, "expected a value before ',', as in 'a,b=(b,a)'");
                self.arena.expr(Expr::Int(0), here)
            } else { self.parse_assigned_value() };
            return Some(self.stmt(Stmt::Unpack { names, value, shadow: false }, start));
        }
        self.restore(mark);
        None
    }

    pub(super) fn guard_if(&mut self, cond: ExprId, body: Vec<StmtId>, start: Span, guard: Span) -> StmtId {
        let sid = self.stmt(Stmt::If { cond_bind: None, cond, then_body: vec![], elifs: vec![], else_body: body }, start);
        self.arena.guard_exits.insert(sid, guard);
        sid
    }

    pub(super) fn parse_same_line_annotation(&mut self, allow_expr_literals: bool) -> Option<TypeExpr> {
        let end = self.pos + self.tokens.iter().skip(self.pos).take(64).take_while(|t| {
            !t.nl_before && !matches!(t.kind, TokKind::Newline | TokKind::Semi)
                && (allow_expr_literals || !matches!(t.kind, TokKind::LBrace | TokKind::Str(_) | TokKind::FStr(_)))
        }).count();
        let before = self.diags.items.len();
        // Brace and receiver lookahead belong to the token view that produced them.
        let mut probe = Parser {
            tokens: &self.tokens[..end], literal_sources: self.literal_sources, source: self.source, branch_pairs: Vec::new(), pos: self.pos,
            prev_span: self.prev_span, list_body: self.list_body, format_tail: self.format_tail,
            no_inline_catch: self.no_inline_catch, in_inline_arm: self.in_inline_arm, stop_at_as: self.stop_at_as,
            in_call_arg: self.in_call_arg, in_list_item: self.in_list_item, spaced_record: self.spaced_record,
            in_brace: self.in_brace, brace_depth: self.brace_depth, statement_line: self.statement_line,
            type_tail: self.type_tail.clone(), inline_if: self.inline_if, value_end: self.value_end, depth: self.depth,
            bounded_annotation: true, brace_close: Vec::new(), scalar_receivers: None,
            arena: self.arena, diags: self.diags,
        };
        if !probe.starts_explicit_type() { return None; }
        let ty = probe.parse_type();
        if probe.diags.items.len() != before || !probe.eat(&TokKind::Eq) { return None; }
        (self.pos, self.prev_span) = (probe.pos, probe.prev_span);
        self.type_tail = probe.type_tail;
        (self.inline_if, self.value_end) = (probe.inline_if, probe.value_end);
        (self.list_body, self.statement_line) = (probe.list_body, probe.statement_line);
        if probe.format_tail.is_none() { self.format_tail = None; }
        Some(ty)
    }

    pub(super) fn annotation_brace_end(&self, idx: usize) -> Option<usize> {
        let mut depth = 1;
        for (i, token) in self.tokens.iter().enumerate().skip(idx + 1) {
            if token.kind == TokKind::LBrace { depth += 1; }
            if token.kind != TokKind::RBrace { continue; }
            depth -= 1;
            if depth == 0 { return Some(i + 1 - self.pos); }
        }
        None
    }

    pub(super) fn reserved_local(&self, typed: bool) -> Option<&'static str> {
        match self.cur().kind {
            TokKind::Pub => Some("'pub' is reserved. Use a different name"),
            TokKind::Fn if typed || !matches!(self.peek(1).kind, TokKind::Ident(_) | TokKind::LParen) => {
                Some("'fn' is reserved. Use a different name")
            }
            _ => None,
        }
    }

    /// Parses typed local declarations (`buf byte[4] = [1, 2, 3, 4]`, `x *T = ...`,
    /// `x []u8`, `x ?[]u8`, `x mod.S = ...`, `x Vec<u64>`).
    pub(super) fn try_parse_typed_decl(
        &mut self, start: Span, scoped: bool, const_prefix: Option<Span>,
    ) -> Option<StmtId> {
        let (spelling, reserved) = match &self.cur().kind {
            TokKind::Ident(s) => (s.as_str(), None),
            _ if !scoped && const_prefix.is_none() => ("_", Some(self.reserved_local(true)?)),
            _ => return None,
        };
        let next = self.peek(1);
        if next.kind != TokKind::Colon && (!next.ws_before || !self.starts_type_at(self.pos + 1)) { return None; }
        let colon = if next.kind == TokKind::Colon {
            if scoped || next.nl_before || self.peek(2).nl_before
                || self.depth >= MAX_NEST / 2 || matches!(spelling, "use" | "let" | "req" | "ens" | "inv")
            {
                return None;
            }
            let replacement = if next.ws_before || self.peek(2).ws_before { "" } else { " " };
            Some((next.span, replacement))
        } else { None };
        let name = spelling.to_owned();
        let star_spaced_rhs = self.spaced_product(self.pos + 1);
        let mark = self.save();
        self.bump();
        let parsed = if colon.is_some() {
            self.bump();
            self.parse_same_line_annotation(false).map(|ty| (ty, true))
        } else {
            let ty = self.parse_type();
            let clean = self.diags.items.len() == mark.diags_len;
            let has_initializer = clean && self.eat(&TokKind::Eq);
            clean.then_some((ty, has_initializer))
        };
        let Some((ty, has_initializer)) = parsed else { self.restore(mark); return None };
        if has_initializer || (!scoped && !star_spaced_rhs && self.at_stmt_end()) {
            if let Some(msg) = reserved {
                self.diags.error("E010", start, msg);
            } else if let Some(prefix) = const_prefix {
                self.local_const_error(prefix);
            } else if let Some((span, replacement)) = colon {
                let msg = "omit ':' in a local, as in 'i uint = 2'. File constants can use 'const LIMIT uint = 8'";
                let fix = Fix { line: 0, at: span.start as usize, old: ":".into(), new: replacement.into() };
                self.diags.error_fix("E010", span, msg, fix);
            }
            let value = has_initializer.then(|| self.parse_assigned_value());
            return Some(self.stmt(Stmt::DeclVar { name, ty: Some(ty), value }, start));
        }
        self.restore(mark);
        None
    }

    // A block consumes its dedent. Only a top-level update makes the next
    // '*' a new statement, since a product can include named call arguments.
    pub(super) fn deref_update(&self) -> bool {
        if !self.previous_source_token().is_some_and(|t| t.kind == TokKind::Dedent) { return false; }
        let mut depth = 0;
        for token in &self.tokens[self.pos + 1..] {
            match &token.kind {
                TokKind::LParen | TokKind::LBrack | TokKind::QLBrack | TokKind::LBrace => depth += 1,
                TokKind::RParen | TokKind::RBrack | TokKind::RBrace => {
                    if depth == 0 { return false; }
                    depth -= 1;
                }
                _ if depth > 0 => {}
                TokKind::Newline | TokKind::Semi | TokKind::Dedent | TokKind::Colon
                | TokKind::If | TokKind::Else | TokKind::Catch => return false,
                TokKind::PlusPlus | TokKind::MinusMinus => return true,
                k if Self::assignment_op(k).is_some() => return true,
                _ => {}
            }
        }
        false
    }

    fn assignment_op(kind: &TokKind) -> Option<AssignOp> {
        Some(match kind {
            TokKind::Eq | TokKind::ColonEq => AssignOp::Set, TokKind::PlusEq => AssignOp::Add,
            TokKind::MinusEq => AssignOp::Sub, TokKind::StarEq => AssignOp::Mul,
            TokKind::SlashEq => AssignOp::Div, TokKind::PctEq => AssignOp::Rem,
            TokKind::AndEq => AssignOp::And, TokKind::OrEq => AssignOp::Or,
            TokKind::CaretEq => AssignOp::Xor, TokKind::ShlEq => AssignOp::Shl,
            TokKind::ShrEq => AssignOp::Shr, TokKind::QQEq => AssignOp::QQ,
            _ => return None,
        })
    }

    // Only a statement destination can be followed by a word assignment.
    pub(super) fn word_assignment(&self, i: usize) -> Option<AssignOp> {
        let name = self.peek(i);
        let TokKind::Ident(s) = &name.kind else { return None };
        if !name.ws_before || name.nl_before { return None; }
        let eq = self.peek(i + 1);
        if eq.kind != TokKind::Eq || eq.grouped_eq || name.span.end != eq.span.start { return None; }
        let prev = self.tokens.get((self.pos + i).checked_sub(1)?)?;
        if !matches!(prev.kind, TokKind::Ident(_) | TokKind::RParen | TokKind::RBrack) { return None; }
        match s.as_str() { "max" => Some(AssignOp::Max), "min" => Some(AssignOp::Min), _ => None }
    }

    pub(super) fn parse_assignment(&mut self) -> Option<(AssignOp, ExprId)> {
        let op = Self::assignment_op(&self.cur().kind).or_else(|| self.word_assignment(0))?;
        if matches!(op, AssignOp::Min | AssignOp::Max) { self.bump(); }
        self.bump();
        let value = if op == AssignOp::Set { self.parse_assigned_value() } else { self.parse_bound_value() };
        Some((op, value))
    }

    pub(super) fn parse_assigned_value(&mut self) -> ExprId {
        self.assigned_value(Self::parse_bound_value).unwrap_or_else(|| self.expr(Expr::Int(0), self.prev_span))
    }

    /// Keep the initializer and any fallback in the same indentation frame.
    pub(super) fn assigned_value<T>(&mut self, read: impl FnOnce(&mut Self) -> T) -> Option<T> {
        if !self.eat(&TokKind::Newline) { return Some(read(self)); }
        let braced = self.brace_depth > 0;
        let missing = if braced {
            self.at_stmt_end() || matches!(self.cur().kind, TokKind::Comma | TokKind::Else | TokKind::Elif)
        } else { !self.eat(&TokKind::Indent) };
        if missing {
            self.diags.error("E016", self.prev_span, "expected indented expression after assignment");
            return None;
        }
        let value = self.with_delim(false, false, |p| p.with_spaced_record(!braced, read));
        if !braced {
            self.skip_nl();
            if !self.eat(&TokKind::Dedent) && !self.at(&TokKind::Eof) {
                self.diags.error("E016", self.cur().span, "expected only one indented expression");
                self.recover_indent();
            }
        }
        Some(value)
    }
}
