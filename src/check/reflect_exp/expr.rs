use super::*;

fn reflected_field<'a>(arena: &Arena, base: ExprId, ec: &'a ExpCtx) -> Option<&'a FieldBind> {
    let Expr::Ident(name) = arena.get_expr(base).0 else {
        return None;
    };
    ec.find_field(name)
}

impl TypeExpr {
    pub(in crate::check) fn any_bound(&self, test: impl Fn(ExprId) -> bool) -> bool {
        self.any_node(&|t| matches!(t, Self::Array { len: ArrayLen::Expr(e), .. } if test(*e)))
    }
}

impl FieldBind {
    fn kind(&self) -> &'static str {
        match self.member { Member::Variant { .. } => "variant", Member::Field { .. } => "field" }
    }
}

impl Checker<'_> {
    pub(in crate::check) fn rf_eval_type(
        &mut self, arena: &mut Arena, id: ExprId, ec: &mut ExpCtx, lim: &mut RfLim, report: bool
    ) -> Option<TyId> {
        // A later tuple element can be a value. Check names before expanding any arguments.
        if matches!(arena.get_expr(id).0, Expr::Deref(_) | Expr::StructLit { .. })
            && !crate::check::defaults::type_parts(arena, id, &mut |part| match arena.get_expr(part).0 {
                Expr::GenericRef { base, .. } => self.rf_generic_type(arena, *base, ec, false).is_some(),
                _ => self.rf_named_type(arena, part, ec).is_some(),
            })
        { return None; }
        self.rf_operand_type(arena, id, ec, lim, report)
    }

    fn rf_operand_type(
        &mut self, arena: &mut Arena, id: ExprId, ec: &mut ExpCtx, lim: &mut RfLim, report: bool
    ) -> Option<TyId> {
        let (e, span) = arena.get_expr(id);
        match e {
            Expr::GenericRef { base, type_args } => {
                let Ok((tmi, name)) = self.rf_generic_type(arena, *base, ec, report)? else {
                    return Some(self.types.error);
                };
                let name = name.to_owned();
                let rargs: Vec<_> = type_args.clone().iter()
                    .map(|ta| self.rf_type_arg(arena, ta, ec, lim, span, report)).collect();
                if rargs.contains(&self.types.error) { return Some(self.types.error); }
                let ty = if self.generic_structs[tmi].contains_key(&name) {
                    self.instantiate_struct(arena, tmi, &name, &rargs, span, report).map(Ty::Struct)
                } else {
                    self.instantiate_enum(arena, tmi, &name, &rargs, span, report).map(Ty::Enum)
                };
                // A rejected specialization still denotes a type. Skip the loop body.
                Some(ty.map_or(self.types.error, |t| self.types.intern(t)))
            }
            Expr::Deref(_) | Expr::StructLit { .. } => {
                let node = e.clone();
                self.compound_type_expr((&node, span), report, |ck, child|
                    ck.rf_operand_type(arena, child, ec, lim, report))
            }
            _ => self.rf_named_type(arena, id, ec),
        }
    }

    // Even an invalid bound can resolve to a zero-length array. Keep the
    // original condition for ordinary checking when a type probe fails.
    pub(in crate::check) fn rf_type_arg(
        &mut self, arena: &mut Arena, te: &TypeExpr, ec: &mut ExpCtx, lim: &mut RfLim, span: Span, report: bool,
    ) -> TyId {
        let mark = self.diags.items.len();
        let expanded = self.rf_expand_te(arena, te, ec, lim, span);
        if lim.hit { return self.types.error; }
        let ty = self.form_type(arena, ec.mi, &expanded, span, Some(ec.subst), true);
        if self.diags.items.len() == mark { return ty; }
        if !report { self.diags.items.truncate(mark); }
        self.types.error
    }

    pub(in crate::check) fn rf_expand_te(
        &mut self, arena: &mut Arena, te: &TypeExpr, ec: &mut ExpCtx, lim: &mut RfLim, span: Span,
    ) -> TypeExpr {
        match te {
            TypeExpr::Qual(m, n) if n == "type" && let Some(fb) = ec.find_field(m)
                && let Member::Field { ty, .. } = fb.member => TypeExpr::Named(format!("__rf${}", ty.0)),
            TypeExpr::Array { inner, len } => {
                let inner = Box::new(self.rf_expand_te(arena, inner, ec, lim, span));
                // Keep the operators and their spans for the ordinary array length checks.
                let len = match len {
                    ArrayLen::Const(n) if let Some(i) = ec.find_idx(n) => ArrayLen::Lit(i),
                    ArrayLen::Prop(n, prop) if let Some(fb) = ec.find_field(n)
                        && let Some(CtVal::Int(v)) = self.member_value(fb, prop) => ArrayLen::Lit(v),
                    ArrayLen::Expr(e) => ArrayLen::Expr(self.rf_expand_expr(arena, *e, ec, lim)),
                    ArrayLen::Const(n) | ArrayLen::Prop(n, _)
                        if ec.find_field(n).is_some() || ec.find_idx(n).is_some() => {
                        let mut id = arena.expr(Expr::Ident(n.clone()), span);
                        if let ArrayLen::Prop(_, name) = len {
                            id = arena.expr(Expr::Field { base: id, name: name.clone() }, span);
                        }
                        ArrayLen::Expr(self.rf_expand_expr(arena, id, ec, lim))
                    }
                    _ => len.clone(),
                };
                TypeExpr::Array { inner, len }
            }
            _ => te.map_children(|child| self.rf_expand_te(arena, child, ec, lim, span)),
        }
    }

    fn rf_block_to_expr(
        &mut self,
        arena: &mut Arena,
        body: &[StmtId],
        ec: &mut ExpCtx,
        lim: &mut RfLim,
        span: Span,
    ) -> ExprId {
        let eb = self.rf_expand_stmts(arena, body, ec, lim);
        if eb.len() == 1
            && let Stmt::Expr(e) = *arena.get_stmt(eb[0]).0
        {
            return e;
        }
        let z = arena.expr(Expr::Int(0), span);
        arena.expr(
            Expr::MatchExpr {
                scrut: z,
                arms: vec![MatchArm {
                    pat: Pattern::Wild,
                    body: eb,
                    span,
                }],
            },
            span,
        )
    }

    pub(super) fn rf_expand_expr(
        &mut self,
        arena: &mut Arena,
        id: ExprId,
        ec: &mut ExpCtx,
        lim: &mut RfLim,
    ) -> ExprId {
        let (e, span) = arena.get_expr(id);
        if !self.rf_tick(lim, span) {
            return arena.expr(Expr::Int(0), span);
        }
        let ne = match e.clone() {
            Expr::Ident(n) => {
                if let Some(idx) = ec.find_idx(&n) {
                    Expr::Int(idx)
                } else if let Some(fb) = ec.find_field(&n) {
                    self.diags.error(
                        "E116",
                        span,
                        format!(
                            "reflection {} variable '{n}' cannot be used as a runtime value",
                            fb.kind()
                        ),
                    );
                    Expr::Int(0)
                } else {
                    Expr::Ident(n)
                }
            }
            Expr::Field { base, name } => {
                if let Some(fb) = reflected_field(arena, base, ec) {
                    if let Some(value) = self.member_value(fb, &name) {
                        return arena.expr(match value {
                            CtVal::Str(s) => Expr::Str(s),
                            CtVal::Int(n) => Expr::Int(n),
                            CtVal::Bool(b) => Expr::Bool(b),
                        }, span);
                    }
                    if name == "type"
                        && let Member::Field { ty, .. } = fb.member
                    {
                        return arena.expr(Expr::Ident(format!("__rf${}", ty.0)), span);
                    }
                    if name == "value"
                        && let Member::Variant { ty, fields } = fb.member
                    {
                        if fields != 0 {
                            let name = &fb.fname;
                            self.diags.error(
                                "E116",
                                span,
                                format!("variant '{name}' needs a payload, filter with 'if v.field_count==0'"),
                            );
                            return arena.expr(Expr::Int(0), span);
                        }
                        let base = arena.expr(Expr::Ident(format!("__rv${}", ty.0)), span);
                        return arena.expr(
                            Expr::Field {
                                base,
                                name: fb.fname.clone(),
                            },
                            span,
                        );
                    }
                    self.diags.error(
                        "E109",
                        span,
                        format!("reflection {} has no property '{name}'", fb.kind()),
                    );
                    return arena.expr(Expr::Int(0), span);
                }
                Expr::Field {
                    base: self.rf_expand_expr(arena, base, ec, lim),
                    name,
                }
            }
            Expr::Call {
                callee,
                type_args,
                args,
            } => {
                if let Expr::Field { base, name } = arena.get_expr(callee).0
                    && (name == "get" || name == "ptr")
                    && let Some(fb) = reflected_field(arena, *base, ec)
                {
                    if matches!(fb.member, Member::Variant { .. }) {
                        return self.rf_expand_expr(arena, callee, ec, lim);
                    }
                    if args.len() != 1 || args[0].name.is_some() || !type_args.is_empty() {
                        self.diags.error(
                            "E111",
                            span,
                            format!("reflection 'f.{name}' expects 1 positional argument"),
                        );
                        return arena.expr(Expr::Int(0), span);
                    }
                    let addr = name == "ptr";
                    let name = fb.fname.clone();
                    let base = self.rf_expand_expr(arena, args[0].value, ec, lim);
                    let fld = arena.expr(Expr::Field { base, name }, span);
                    return if addr {
                        arena.expr(Expr::AddrOf(fld), span)
                    } else {
                        fld
                    };
                }
                let c2 = self.rf_expand_expr(arena, callee, ec, lim);
                let tas = type_args.iter().map(|t| self.rf_expand_te(arena, t, ec, lim, span)).collect();
                let args2 = args
                    .into_iter()
                    .map(|a| CallArg {
                        name: a.name,
                        value: self.rf_expand_expr(arena, a.value, ec, lim),
                    })
                    .collect();
                Expr::Call {
                    callee: c2,
                    type_args: tas,
                    args: args2,
                }
            }
            Expr::IfExpr {
                cond_bind,
                cond,
                then_body,
                elifs,
                else_body,
            } => {
                let (live, fallback) =
                    self.rf_simplify_if(arena, (cond_bind, cond, then_body), elifs, else_body, ec, lim);
                let Some((first, elifs)) = self.rf_expand_branches(arena, live, ec, lim) else {
                    return self.rf_block_to_expr(arena, &fallback, ec, lim, span);
                };
                let (cond_bind, cond, then_body) = first;
                let else_body = self.rf_expand_stmts(arena, &fallback, ec, lim);
                Expr::IfExpr {
                    cond_bind,
                    cond,
                    then_body,
                    elifs,
                    else_body,
                }
            }
            Expr::MatchExpr { scrut, arms } => {
                if let Some((cv, true)) = self.rf_eval_ct(arena, scrut, ec, lim)
                    && let Some(picked) = self.rf_prune_match(ec.mi, &cv, &arms)
                    && !block_diverges(arena, &picked)
                {
                    return self.rf_block_to_expr(arena, &picked, ec, lim, span);
                }
                let scrut = self.rf_expand_expr(arena, scrut, ec, lim);
                let arms = self.rf_expand_arms(arena, arms, ec, lim);
                Expr::MatchExpr { scrut, arms }
            }
            Expr::FStr(ps) => arena.map_fstr(ps, |a, e| self.rf_expand_expr(a, e, ec, lim)),
            Expr::ArrayLit(es) => Expr::ArrayLit(
                es.into_iter()
                    .map(|x| self.rf_expand_expr(arena, x, ec, lim))
                    .collect(),
            ),
            Expr::Unary { op, inner } => Expr::Unary {
                op,
                inner: self.rf_expand_expr(arena, inner, ec, lim),
            },
            Expr::Binary { op, lhs, rhs } => Expr::Binary {
                op,
                lhs: self.rf_expand_expr(arena, lhs, ec, lim),
                rhs: self.rf_expand_expr(arena, rhs, ec, lim),
            },
            Expr::ChainedCmp { vals, ops } => Expr::ChainedCmp {
                vals: vals
                    .into_iter()
                    .map(|x| self.rf_expand_expr(arena, x, ec, lim))
                    .collect(),
                ops,
            },
            Expr::InList { val, items } => Expr::InList {
                val: self.rf_expand_expr(arena, val, ec, lim),
                items: items
                    .into_iter()
                    .map(|x| self.rf_expand_expr(arena, x, ec, lim))
                    .collect(),
            },
            Expr::Index { base, idx, checked } => Expr::Index {
                base: self.rf_expand_expr(arena, base, ec, lim),
                idx: self.rf_expand_expr(arena, idx, ec, lim),
                checked,
            },
            Expr::Slice { base, start, end } => Expr::Slice {
                base: self.rf_expand_expr(arena, base, ec, lim),
                start: start.map(|x| self.rf_expand_expr(arena, x, ec, lim)),
                end: end.map(|x| self.rf_expand_expr(arena, x, ec, lim)),
            },
            Expr::Cast { ty, inner } => Expr::Cast {
                ty: self.rf_expand_te(arena, &ty, ec, lim, span),
                inner: self.rf_expand_expr(arena, inner, ec, lim),
            },
            Expr::StructLit { ty, fields } => Expr::StructLit {
                ty: ty.map(|t| self.rf_expand_te(arena, &t, ec, lim, span)),
                fields: fields
                    .into_iter()
                    .map(|f| LitField {
                        value: self.rf_expand_expr(arena, f.value, ec, lim),
                        ..f
                    })
                    .collect(),
            },
            Expr::Trust { is_arena, body } => Expr::Trust {
                is_arena,
                body: self.rf_expand_stmts(arena, &body, ec, lim),
            },
            Expr::Try(x) => Expr::Try(self.rf_expand_expr(arena, x, ec, lim)),
            Expr::Catch {
                inner,
                arms,
                propagate,
            } => Expr::Catch {
                inner: self.rf_expand_expr(arena, inner, ec, lim),
                arms: arms
                    .into_iter()
                    .map(|a| CatchArm {
                        tags: a.tags,
                        is_payload: a.is_payload,
                        bind: a.bind,
                        body: self.rf_expand_stmts(arena, &a.body, ec, lim),
                    })
                    .collect(),
                propagate,
            },
            Expr::Coalesce { lhs, rhs } => Expr::Coalesce {
                lhs: self.rf_expand_expr(arena, lhs, ec, lim),
                rhs: self.rf_expand_expr(arena, rhs, ec, lim),
            },
            Expr::AddrOf(x) => Expr::AddrOf(self.rf_expand_expr(arena, x, ec, lim)),
            Expr::Deref(x) => Expr::Deref(self.rf_expand_expr(arena, x, ec, lim)),
            Expr::GenericRef { base, type_args } => Expr::GenericRef {
                base: self.rf_expand_expr(arena, base, ec, lim),
                type_args: type_args.iter().map(|t| self.rf_expand_te(arena, t, ec, lim, span)).collect(),
            },
            Expr::Lambda {
                params,
                body,
                move_captures,
            } => {
                let mark = ec.scope.len();
                let mut ps = params;
                for p in &mut ps {
                    if let Some(t) = &p.ty {
                        p.ty = Some(self.rf_expand_te(arena, t, ec, lim, p.span));
                    }
                }
                ec.scope.extend(ps.iter().map(|p| p.name.clone()));
                let saved = ec.brk_flag.take();
                let b2 = self.rf_expand_stmts(arena, &body, ec, lim);
                ec.brk_flag = saved;
                ec.scope.truncate(mark);
                Expr::Lambda {
                    params: ps,
                    body: b2,
                    move_captures,
                }
            }
            lit => lit,
        };
        arena.expr(ne, span)
    }
}
