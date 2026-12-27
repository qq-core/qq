use super::{Parser, Span};

/// Restoring a speculative parse must also discard its type annotations.
#[derive(Clone, Copy)]
pub(super) struct Mark {
    list_body: (usize, usize),
    pos: usize,
    prev_span: Span,
    pub(super) diags_len: usize,
    pending_gt: bool,
    type_arg_depth: usize,
    depth: u32,
    has_payload_type: bool,
    has_fallible_callable_type: bool,
}

impl Parser<'_> {
    pub(super) fn save(&self) -> Mark {
        Mark {
            list_body: self.list_body,
            pos: self.pos,
            prev_span: self.prev_span,
            diags_len: self.diags.items.len(),
            pending_gt: self.pending_gt,
            type_arg_depth: self.type_arg_depth,
            depth: self.depth,
            has_payload_type: self.arena.has_payload_type,
            has_fallible_callable_type: self.arena.has_fallible_callable_type,
        }
    }

    pub(super) fn restore(&mut self, m: Mark) {
        self.list_body = m.list_body;
        self.pos = m.pos;
        self.prev_span = m.prev_span;
        self.pending_gt = m.pending_gt;
        self.type_arg_depth = m.type_arg_depth;
        self.depth = m.depth;
        self.arena.has_payload_type = m.has_payload_type;
        self.arena.has_fallible_callable_type = m.has_fallible_callable_type;
        self.diags.items.truncate(m.diags_len);
    }
}
