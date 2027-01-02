//! Lexical visibility and the binding values retained by callbacks.
use super::Mask;

#[derive(Clone, Copy)]
enum Value { Inline(Mask), Retained(usize) }

#[derive(Default)]
pub(super) struct Locals {
    pub body_scope: usize,
    visible: Vec<(String, Value, bool)>,
    retained: Vec<Mask>,
}

pub(super) struct Saved {
    nested: Vec<(String, Value, bool)>,
    visible: Vec<Mask>,
    retained: Vec<Mask>,
}

impl Locals {
    pub(super) fn binding(&self, name: &str) -> Option<usize> {
        self.visible.iter().rposition(|(candidate, _, _)| candidate == name)
    }

    pub(super) fn parameter(&self, name: &str) -> bool {
        self.binding(name).is_some_and(|id| self.visible[id].2)
    }

    pub(super) fn len(&self) -> usize { self.visible.len() }

    pub(super) fn push(&mut self, (name, mask, parameter): (String, Mask, bool)) {
        self.visible.push((name, Value::Inline(mask), parameter));
    }

    pub(super) fn truncate(&mut self, scope: usize) { self.visible.truncate(scope); }

    pub(super) fn mask(&self, id: usize) -> Mask {
        match self.visible[id].1 {
            Value::Inline(mask) => mask,
            Value::Retained(binding) => self.retained[binding],
        }
    }

    pub(super) fn mask_mut(&mut self, id: usize) -> &mut Mask {
        match &mut self.visible[id].1 {
            Value::Inline(mask) => mask,
            Value::Retained(binding) => &mut self.retained[*binding],
        }
    }

    // Only captured bindings need to survive their lexical scope.
    pub(super) fn capture(&mut self, name: &str) -> Option<usize> {
        let id = self.binding(name)?;
        match self.visible[id].1 {
            Value::Retained(binding) => Some(binding),
            Value::Inline(mask) => {
                let binding = self.retained.len();
                self.retained.push(mask);
                self.visible[id].1 = Value::Retained(binding);
                Some(binding)
            }
        }
    }

    pub(super) fn captured(&self, binding: usize) -> Mask { self.retained[binding] }

    pub(super) fn captured_mut(&mut self, binding: usize) -> &mut Mask { &mut self.retained[binding] }

    pub(super) fn snapshot(&self) -> Saved {
        let visible = (0..self.visible.len()).map(|id| self.mask(id)).collect();
        Saved { nested: Vec::new(), visible, retained: self.retained.clone() }
    }

    // A postcondition sees function locals, even on a return from a nested block.
    pub(super) fn postcondition_scope(&mut self) -> Saved {
        let nested = self.visible.split_off(self.body_scope);
        Saved { nested, ..self.snapshot() }
    }

    pub(super) fn restore(&mut self, saved: Saved) {
        self.visible.truncate(saved.visible.len());
        self.retained[..saved.retained.len()].copy_from_slice(&saved.retained);
        for (id, mask) in saved.visible.into_iter().enumerate() { *self.mask_mut(id) = mask; }
        self.visible.extend(saved.nested);
    }
}
