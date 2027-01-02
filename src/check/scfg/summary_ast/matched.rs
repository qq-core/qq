//! Preserve checked enum payload origins in interprocedural summaries.
use super::*;
use crate::ast::{CallArg, MatchArm, Pattern};
use crate::check::patterns::{binding_layout, bindings};
use crate::check::safety_util::match_is_exhaustive;
use crate::types::EnumInfo;

// Different tags can have unrelated pointers at the same field index.
// Fold the long tail into the final representable store-path component.
pub(in crate::check::scfg) fn payload_slot(en: &EnumInfo, tag: usize, field: usize) -> u32 {
    let prefix: usize = en.variants.iter().take(tag).map(|v| v.fields.len()).sum();
    (prefix + field).min(30) as u32
}

fn payload_fields(pat: &Pattern, en: &EnumInfo, name: &str) -> u32 {
    match pat {
        Pattern::Or(ps) => ps.iter().fold(0, |bits, p| bits | payload_fields(p, en, name)),
        Pattern::Variant { name: tag, binds, .. } => {
            let Some(tag) = en.variant_index(tag) else { return 0 };
            binds.iter().position(|b| b == name).map_or(0, |field| 1 << payload_slot(en, tag, field))
        }
        _ => 0,
    }
}

struct Constructor<'a> {
    info: &'a EnumInfo,
    variant: usize,
    args: &'a [CallArg],
    fields: Vec<usize>,
}

fn constructor(c: &Checked, id: ExprId) -> Option<Constructor<'_>> {
    let (eid, false) = c.types.enum_id_of(c.ty_of(id))? else { return None };
    let info = &c.types.enums[eid.0 as usize];
    if !info.is_tagged { return None; }
    let (args, res) = match c.program.arena.get_expr(id).0 {
        Expr::Call { args, .. } => (args.as_slice(), c.expr_res.get(&id)),
        Expr::Ident(_) | Expr::DotIdent(_) | Expr::Field { .. } => (&[][..], c.expr_res.get(&id)),
        _ => return None,
    };
    let (found, variant) = match res? {
        ExprRes::EnumVal(e, v) | ExprRes::EnumConstruct(e, v) => (*e, *v as usize),
        _ => return None,
    };
    if found != eid { return None; }
    let fields = &info.variants.get(variant)?.fields;
    if fields.len() != args.len() { return None; }
    let mut order = Vec::with_capacity(args.len());
    for (i, arg) in args.iter().enumerate() {
        let field = arg.name.as_ref().map_or(Some(i), |name| fields.iter().position(|f| f.0 == *name))?;
        if order.contains(&field) { return None; }
        order.push(field);
    }
    Some(Constructor { info, variant, args, fields: order })
}

fn variant_hit<'a>(pat: &'a Pattern, en: &EnumInfo, variant: usize) -> Option<Option<&'a Pattern>> {
    match pat {
        Pattern::Wild => Some(Some(pat)),
        Pattern::Variant { name, .. } => Some((en.variant_index(name)? == variant).then_some(pat)),
        Pattern::Or(alternatives) => {
            for alternative in alternatives {
                if let Some(hit) = variant_hit(alternative, en, variant)? { return Some(Some(hit)); }
            }
            Some(None)
        }
        _ => None,
    }
}

fn matching_arm<'a>(ctor: &Constructor<'_>, arms: &'a [MatchArm]) -> Option<Option<(&'a MatchArm, &'a Pattern)>> {
    for arm in arms {
        if let Some(pat) = variant_hit(&arm.pat, ctor.info, ctor.variant)? { return Some(Some((arm, pat))); }
    }
    Some(None)
}

pub(in crate::check::scfg) fn adjacent_initializer(c: &Checked, scrut: ExprId, previous: StmtId) -> Option<ExprId> {
    let Expr::Ident(_) = c.program.arena.get_expr(scrut).0 else { return None };
    let ExprRes::Local(scrut_name) = c.expr_res.get(&scrut)? else { return None };
    let value = match c.program.arena.get_stmt(previous).0 {
        Stmt::Assign { target, value, op: crate::ast::AssignOp::Set } if matches!(c.program.arena.get_expr(*target).0, Expr::Ident(_))
            && matches!(c.expr_res.get(target), Some(ExprRes::Local(name)) if name == scrut_name) => *value,
        Stmt::DeclVar { name, value: Some(value), .. } if name == scrut_name => *value,
        _ => return None,
    };
    (c.ty_of(value) == c.ty_of(scrut)).then_some(value)
}

impl Walk<'_> {
    fn inert_arguments(&self, ctor: &Constructor<'_>) -> bool {
        let c = self.c;
        // The preceding assignment cannot change these distinct local pointer values.
        ctor.args.iter().all(|a| matches!(c.program.arena.get_expr(a.value).0, Expr::Ident(_))
            && matches!(c.expr_res.get(&a.value), Some(ExprRes::Local(_)))
            && matches!(c.types.get(c.ty_of(a.value)), Ty::Ptr { .. }))
    }

    pub(super) fn scan_match(
        &mut self, scrut: ExprId, arms: &[MatchArm],
        result: Option<ResultPlace>, previous: Option<StmtId>,
    ) -> Mask {
        let c = self.c;
        // Overwriting a move value may run cleanup between the initializer and the match.
        let owner = previous.filter(|_| !self.facts.moves(c.ty_of(scrut)))
            .and_then(|stmt| adjacent_initializer(c, scrut, stmt));
        let use_local = owner.is_some();
        let ctor = constructor(c, owner.unwrap_or(scrut)).filter(|ctor| !use_local || self.inert_arguments(ctor));
        if let Some(ctor) = ctor && let Some(chosen) = matching_arm(&ctor, arms) {
            let mut values = vec![EMPTY; ctor.fields.len()];
            for (arg, field) in ctor.args.iter().zip(ctor.fields) {
                let expected = ctor.info.variants[ctor.variant].fields[field].1;
                values[field] = if use_local { self.ident(arg.value) } else { self.payload(arg.value, Some(expected)) };
            }
            let Some((arm, pattern)) = chosen else { return EMPTY };
            let scope = self.locals.len();
            bindings(&arm.pat, ctor.info, &mut |_, name, _| {
                if let Some(field) = binding_layout(pattern, ctor.info).position(|(n, _)| n == name) {
                    self.locals.push((name.to_owned(), values[field], false));
                }
            });
            return self.match_arm(scope, &arm.body, result);
        }

        let input = self.expr(scrut);
        let possible = c.types.enum_id_of(c.ty_of(scrut));
        let mut out = EMPTY;
        let entry = self.close.current;
        let mut common: Option<close::Closed> = None;
        for arm in arms {
            self.close.current = entry;
            let scope = self.locals.len();
            if let Some((eid, borrowed)) = possible {
                let info = &c.types.enums[eid.0 as usize];
                bindings(&arm.pat, info, &mut |_, name, ty| {
                    let mut origin = if borrowed || self.facts.escape(ty) { input } else { EMPTY };
                    if matches!(c.types.get(ty), Ty::Ptr { .. }) { origin.9 = payload_fields(&arm.pat, info, name); }
                    self.locals.push((name.to_owned(), origin, false));
                });
            }
            let value = self.match_arm(scope, &arm.body, result);
            out = join(out, value, &mut self.origins);
            let closed = self.close.current;
            common = Some(common.map_or(closed, |prior| prior.intersect(closed, &mut self.origins)));
        }
        // An uncovered case can skip both a close and a replacement.
        self.close.current = common.unwrap_or(entry);
        if self.close.current != entry && !match_is_exhaustive(&c.types, c.ty_of(scrut), arms) {
            self.close.current = entry.intersect(self.close.current, &mut self.origins);
        }
        out
    }

    fn match_arm(&mut self, scope: usize, body: &[StmtId], result: Option<ResultPlace>) -> Mask {
        let out = self.stmts(body, result);
        self.locals.truncate(scope);
        out
    }
}
