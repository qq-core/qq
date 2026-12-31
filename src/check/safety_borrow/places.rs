use super::super::safety::globals::owner_key;
use super::{Arena, Checker, Expr, ExprId, ExprRes, FxSet, PlaceBorrow, PlaceKey, SCtx, State, Ty, VarId};

impl Checker<'_> {
    pub(in super::super) fn peel_place_segs(
        &self,
        arena: &Arena,
        mut cur: ExprId,
        alias_key: bool,
    ) -> (ExprId, Vec<String>, bool) {
        let (mut segs, mut dynamic) = (Vec::new(), false);
        while !matches!(
            self.expr_res.get(&cur),
            Some(ExprRes::SelfField(..) | ExprRes::Global(..) | ExprRes::WithField(..))
        ) {
            match arena.get_expr(cur).0 {
                Expr::Field { base, name } => {
                    segs.push(format!(".{name}"));
                    cur = *base;
                }
                Expr::Index { base, idx, .. } => {
                    if let Expr::Int(k) = arena.get_expr(*idx).0 {
                        segs.push(format!("[{k}]"));
                    } else {
                        segs.clear();
                        dynamic = true;
                    }
                    cur = *base;
                }
                Expr::Deref(inner) if !alias_key && !segs.is_empty() => cur = *inner,
                // A field selected through &place still belongs to place.
                Expr::Cast { inner, .. } | Expr::AddrOf(inner) if alias_key => cur = *inner,
                _ => break,
            }
        }
        (cur, segs, dynamic)
    }

    pub(in super::super) fn join_segs(mut segs: Vec<String>, head: Option<&str>) -> String {
        if let Some(h) = head {
            segs.push(format!(".{h}"));
        }
        segs.reverse();
        segs.concat()
    }

    pub(in super::super) fn collect_place_keys(
        &self,
        arena: &Arena,
        id: ExprId,
        sc: &SCtx,
        st: &State,
        out: &mut Vec<PlaceKey>,
    ) {
        let (cur, segs, _) = self.peel_place_segs(arena, id, true);
        let push_borrows = |vid: VarId, out: &mut Vec<PlaceKey>| {
            if let Some(bs) = st.borrows.get(&vid) {
                let is_p = sc.params.contains_key(&vid);
                for &o in bs {
                    if !(is_p && st.inherited.contains(&(vid, o))) {
                        out.push((owner_key(o), sc.name_of(o).to_string(), String::new()));
                    }
                }
            }
        };
        match self.expr_res.get(&cur) {
            Some(ExprRes::SelfField(sid, idx)) => {
                let k = sc.self_vid.map_or_else(|| "#self".into(), |v| format!("#{v}"));
                return out.push((
                    k,
                    "self".into(),
                    Self::join_segs(segs, Some(&self.types.structs[sid.0 as usize].fields[*idx].name)),
                ));
            }
            Some(ExprRes::Global(gid)) => {
                return out.push((
                    format!("@g{}", gid.0),
                    self.globals[gid.0 as usize].name.clone(),
                    Self::join_segs(segs, None),
                ));
            }
            Some(ExprRes::WithField(wn, sid, idx)) => {
                let path = Self::join_segs(segs, Some(&self.types.structs[sid.0 as usize].fields[*idx].name));
                if let Some(vid) = self.with_root_vid(sc, wn, *sid) {
                    out.push((format!("#{vid}"), sc.name_of(vid).to_string(), path));
                    push_borrows(vid, out);
                } else {
                    out.push((wn.clone(), wn.clone(), path));
                }
                return;
            }
            _ => {}
        }
        match arena.get_expr(cur).0 {
            Expr::Ident(n) if self.is_local_expr(cur) => {
                if let Some(vid) = sc.lookup(n) {
                    let path = Self::join_segs(segs, None);
                    if self.is_ty(cur, |t| matches!(t, Ty::Ptr { .. })) {
                        if !path.is_empty() {
                            push_borrows(vid, out);
                            self.push_param_alias_keys(vid, &path, sc, st, out);
                        }
                        if let Some(gs) = st.glob_alias.get(&vid) {
                            for &g in gs {
                                out.push((format!("@g{g}"), self.globals[g as usize].name.clone(), path.clone()));
                            }
                        }
                    }
                    out.push((format!("#{vid}"), n.clone(), path));
                }
            }
            Expr::Deref(inner) => {
                let mut tmp = Vec::new();
                self.collect_place_keys(arena, *inner, sc, st, &mut tmp);
                for (rk, dn, _) in tmp {
                    out.push((rk, dn, String::new()));
                }
                let mut bs = FxSet::default();
                self.collect_ptr_borrows(arena, *inner, sc, st, &mut bs);
                for o in bs {
                    out.push((owner_key(o), sc.name_of(o).to_string(), String::new()));
                }
            }
            _ => {}
        }
    }

    pub(in super::super) fn push_keys(
        &self,
        arena: &Arena,
        id: ExprId,
        is_mut: bool,
        sc: &SCtx,
        st: &State,
        out: &mut Vec<PlaceBorrow>,
    ) {
        let mut ks = Vec::new();
        self.collect_place_keys(arena, id, sc, st, &mut ks);
        out.extend(ks.into_iter().map(|(rk, dn, p)| (rk, dn, p, is_mut.into())));
    }
}
