use super::{Parser, Span, Token};

/// Restoring a speculative parse must also discard its type annotations.
pub(super) struct Mark {
    list_body: (usize, usize),
    pub(super) pos: usize,
    prev_span: Span,
    pub(super) diags_len: usize,
    type_tail: Option<Token>,
    inline_if: bool,
    value_end: u8,
    depth: u32,
    has_payload_type: bool,
    callable_sites_len: usize,
}

impl Parser<'_> {
    pub(super) fn save(&self) -> Mark {
        Mark {
            list_body: self.list_body,
            pos: self.pos,
            prev_span: self.prev_span,
            diags_len: self.diags.items.len(),
            type_tail: self.type_tail.clone(),
            inline_if: self.inline_if,
            value_end: self.value_end,
            depth: self.depth,
            has_payload_type: self.arena.has_payload_type,
            callable_sites_len: self.arena.callable_sites.len(),
        }
    }

    pub(super) fn restore(&mut self, m: Mark) {
        self.list_body = m.list_body;
        self.pos = m.pos;
        self.prev_span = m.prev_span;
        self.type_tail = m.type_tail;
        self.inline_if = m.inline_if;
        self.value_end = m.value_end;
        self.depth = m.depth;
        self.arena.has_payload_type = m.has_payload_type;
        self.arena.callable_sites.truncate(m.callable_sites_len);
        self.diags.items.truncate(m.diags_len);
    }
}
