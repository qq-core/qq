use super::{Lowerer, VarLoc};
use std::collections::HashMap;

pub(in crate::mir) struct Scope {
    pub(in crate::mir) bindings: HashMap<String, VarLoc>,
    parent: Option<usize>,
    visible_from_post: bool,
}

impl Scope {
    pub(super) fn function() -> Self {
        Self { bindings: HashMap::new(), parent: None, visible_from_post: true }
    }
}

impl Lowerer<'_> {
    fn push_linked_scope(&mut self, parent: usize, visible_from_post: bool) {
        self.scopes.push(Scope { bindings: HashMap::new(), parent: Some(parent), visible_from_post });
    }

    pub(in crate::mir) fn push_scope(&mut self) {
        self.push_linked_scope(self.scopes.len() - 1, false);
    }

    pub(in crate::mir) fn push_body_scope(&mut self) {
        self.push_linked_scope(self.scopes.len() - 1, true);
    }

    pub(in crate::mir) fn push_defer_scope(&mut self) {
        let parent = self.scopes.len() - 1;
        self.push_linked_scope(parent, self.scopes[parent].visible_from_post);
    }

    pub(in crate::mir) fn push_postcondition_scope(&mut self) {
        // Keep the active scopes for cleanup while resolving ens in the function body scope.
        let parent = self.scopes.iter().rposition(|s| s.visible_from_post).expect("function scope");
        self.push_linked_scope(parent, false);
    }

    pub(in crate::mir) fn lookup_var(&self, name: &str) -> Option<VarLoc> {
        let mut index = self.scopes.len().checked_sub(1);
        while let Some(i) = index {
            let scope = &self.scopes[i];
            if let Some(&loc) = scope.bindings.get(name) { return Some(loc); }
            index = scope.parent;
        }
        None
    }
}
