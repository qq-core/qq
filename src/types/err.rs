//! A tag has one schema per error set. Independent functions may disagree.
use super::TyId;
use crate::span::Span;
use std::collections::{BTreeMap, btree_map::Keys};
use std::hash::{Hash, Hasher};

#[derive(Debug, Clone, Default)]
pub struct ErrSet(BTreeMap<String, (Option<TyId>, Span)>);

impl PartialEq for ErrSet {
    fn eq(&self, other: &Self) -> bool {
        self.0.len() == other.0.len() && self.0.iter().zip(&other.0).all(|((a, (at, _)), (b, (bt, _)))| a == b && at == bt)
    }
}

impl Eq for ErrSet {}

impl Hash for ErrSet {
    fn hash<H: Hasher>(&self, h: &mut H) {
        self.0.len().hash(h);
        for (tag, (ty, _)) in &self.0 { tag.hash(h); ty.hash(h); }
    }
}

#[derive(Debug, Clone, PartialEq, Eq, Hash)]
pub enum CallableErrors {
    Open,
    Closed(ErrSet),
}

impl CallableErrors {
    pub(crate) fn result_types(ret: TyId, errors: Option<&Self>) -> impl Iterator<Item = TyId> {
        std::iter::once(ret).chain(errors.into_iter().flat_map(Self::payload_types))
    }

    pub(crate) fn payload_types(&self) -> impl Iterator<Item = TyId> + '_ {
        self.closed_tags().into_iter().flat_map(ErrSet::payloads)
    }

    pub(crate) fn closed_tags(&self) -> Option<&ErrSet> {
        match self {
            Self::Closed(set) if !set.is_empty() => Some(set),
            _ => None,
        }
    }
}

impl ErrSet {
    pub fn new() -> Self { Self::default() }
    pub fn is_empty(&self) -> bool { self.0.is_empty() }
    pub fn has_payloads(&self) -> bool { self.payloads().next().is_some() }
    fn payloads(&self) -> impl Iterator<Item = TyId> + '_ {
        self.tag_payloads().flatten()
    }
    pub(crate) fn tag_payloads(&self) -> impl Iterator<Item = Option<TyId>> + '_ {
        self.0.values().map(|(ty, _)| *ty)
    }
    // Tags with the same layout may still be different types. Keep the first
    // occurrence of each concrete type in tag order for the internal call ABI.
    pub(crate) fn payload_types(&self) -> Vec<TyId> {
        let mut result = Vec::new();
        for ty in self.payloads() {
            if !result.contains(&ty) { result.push(ty); }
        }
        result
    }
    pub(crate) fn fits(&self, allowed: &Self) -> bool {
        self.iter().all(|tag| allowed.contains(tag) && self.payload(tag) == allowed.payload(tag))
    }
    pub fn contains(&self, tag: &str) -> bool { self.0.contains_key(tag) }
    pub fn iter(&self) -> Keys<'_, String, (Option<TyId>, Span)> { self.0.keys() }
    pub fn payload(&self, tag: &str) -> Option<TyId> { self.0.get(tag)?.0 }
    pub(crate) fn member(&self, tag: &str) -> Option<(Option<TyId>, Span)> { self.0.get(tag).copied() }
    pub(crate) fn add(&mut self, tag: &str, ty: Option<TyId>, span: Span) {
        self.0.insert(tag.into(), (ty, span));
    }
    pub(crate) fn insert(&mut self, tag: String) { self.0.insert(tag, (None, Span::default())); }
    pub(crate) fn remove(&mut self, tag: &str) { self.0.remove(tag); }
    pub(crate) fn clear(&mut self) { self.0.clear(); }
    pub(crate) fn difference<'a>(&'a self, other: &'a Self) -> impl Iterator<Item = &'a String> {
        self.iter().filter(|t| !other.contains(t))
    }
}

impl<'a> IntoIterator for &'a ErrSet {
    type Item = &'a String;
    type IntoIter = Keys<'a, String, (Option<TyId>, Span)>;
    fn into_iter(self) -> Self::IntoIter { self.iter() }
}
