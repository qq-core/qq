use super::{BlockMode, FrameOpts, Parser, TokKind, expr_layout};

mod branch_recovery;

impl Parser<'_> {
    fn push_framed_item<T>(
        &mut self,
        opts: FrameOpts,
        out: &mut Vec<T>,
        parse_item: &mut impl FnMut(&mut Self) -> Option<T>,
        recover_line: bool,
    ) {
        let before = self.pos;
        if let Some(v) = parse_item(self) {
            out.push(v);
        }
        if self.at(&TokKind::Comma) {
            if opts.allow_comma {
                self.bump();
            } else {
                self.statement_comma(before, recover_line);
            }
        }
        self.eat(&TokKind::Semi);
        if self.pos == before {
            if recover_line {
                self.recover_line();
            } else {
                self.bump();
            }
        }
    }

    /// Parses a `{ ... }`, `:\n<Indent> ... <Dedent>`, or `: inline` block with progress guards.
    pub(crate) fn parse_framed<T>(
        &mut self,
        opts: FrameOpts,
        mut parse_item: impl FnMut(&mut Self) -> Option<T>,
    ) -> Vec<T> {
        let (mut items, prev_brace, prev_iif, prev_ve) =
            (Vec::new(), self.in_brace, self.in_inline_if(), self.val_end());
        let prev_catch = self.no_inline_catch;
        let (prev_record, statement_line) = (self.spaced_record, self.statement_line);
        if opts.require_delim && !matches!(self.cur().kind, TokKind::Colon | TokKind::LBrace) {
            self.recover_bool_words();
        }
        if self.eat(&TokKind::LBrace) {
            self.brace_depth += 1;
            self.in_brace = true;
            self.no_inline_catch = false;
            self.set_in_inline_if(false);
            self.set_val_end(u8::from(opts.val_block));
            self.spaced_record = false;
            while !matches!(self.cur().kind, TokKind::RBrace | TokKind::Eof) {
                self.skip_nl_and_docs();
                if opts.allow_comma && self.eat(&TokKind::Comma) {
                    continue;
                }
                if matches!(self.cur().kind, TokKind::RBrace | TokKind::Eof) {
                    break;
                }
                if !opts.allow_comma {
                    self.statement_line = expr_layout::StatementLine::new(self.pos);
                }
                self.push_framed_item(opts, &mut items, &mut parse_item, false);
            }
            self.in_brace = prev_brace;
            self.no_inline_catch = prev_catch;
            self.set_in_inline_if(prev_iif);
            self.set_val_end(prev_ve);
            self.spaced_record = prev_record;
            self.statement_line = statement_line;
            self.brace_depth -= 1;
            self.expect(&TokKind::RBrace, "`}`");
            return items;
        }
        if !self.eat(&TokKind::Colon) {
            if opts.require_delim {
                self.expect(&TokKind::Colon, "`:` or `{`");
            }
            return items;
        }
        let colon = self.pos - 1;
        if self.eat(&TokKind::Newline) {
            self.in_brace = false;
            self.no_inline_catch = false;
            self.set_in_inline_if(false);
            self.set_val_end(if opts.val_block { 2 } else { 0 });
            self.spaced_record = opts.mode == BlockMode::SingleInline && !opts.allow_comma;
            if self.eat(&TokKind::Indent) {
                while !matches!(self.cur().kind, TokKind::Dedent | TokKind::Eof) {
                    self.skip_nl_and_docs();
                    if matches!(self.cur().kind, TokKind::Dedent | TokKind::Eof) {
                        break;
                    }
                    self.push_framed_item(opts, &mut items, &mut parse_item, true);
                    let prev_ok = self.previous_source_token().is_some_and(|t|
                        matches!(t.kind, TokKind::Dedent | TokKind::Newline | TokKind::Semi));
                    if opts.mode == BlockMode::SingleInline && !opts.allow_comma && !self.at_stmt_end() && !prev_ok {
                        if !self.recover_bool_words() {
                            self.unexpected_token("E010", "in statement");
                        }
                        self.recover_line();
                    }
                }
                self.eat(&TokKind::Dedent);
            } else if opts.require_indent {
                self.emit_missing_indent(opts.if_branch, opts.val_block, self.tokens[colon].span);
                if self.brace_depth > 0 { self.recover_rejected_branch(opts.branch_header); }
            }
            self.in_brace = prev_brace;
            self.no_inline_catch = prev_catch;
            self.set_in_inline_if(prev_iif);
            self.set_val_end(prev_ve);
            self.spaced_record = prev_record;
            return items;
        }
        if self.brace_depth > 0 && opts.require_indent && self.cur().nl_before {
            self.emit_braced_indent("E010", self.tokens[colon].span, opts.if_branch);
            self.recover_rejected_branch(opts.branch_header);
            return items;
        }
        if opts.mode == BlockMode::SingleInline {
            if opts.if_branch {
                self.set_in_inline_if(true);
            }
            self.set_val_end(if opts.val_block { 3 } else { 0 });
            let allow_record = !opts.allow_comma && (opts.fn_body || prev_record);
            if !self.at_stmt_end()
                && let Some(v) = self.with_spaced_record(allow_record, &mut parse_item)
            {
                items.push(v);
                self.note_list_body(colon);
                if opts.fn_body && self.at(&TokKind::Comma) {
                    self.statement_comma(colon + 1, true);
                }
                if !prev_brace && !opts.allow_comma && self.at(&TokKind::Semi) {
                    self.diags.error("E017", self.cur().span, "use `{ ... }` for multiple statements after `:`");
                    if opts.fn_body {
                        self.recover_line();
                    } else {
                        self.skip_to_line_end();
                    }
                }
            }
            self.set_in_inline_if(prev_iif);
            self.set_val_end(prev_ve);
        } else {
            while !self.at_stmt_end() {
                self.push_framed_item(opts, &mut items, &mut parse_item, false);
            }
        }
        items
    }
}
