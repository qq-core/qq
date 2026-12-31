use super::*;

impl Checker<'_> {
    pub(in crate::check) fn ensure_iface_methods(&mut self, arena: &Arena, sid: StructId, iid: IfaceId, span: Span) {
        if self.types.structs[sid.0 as usize].generic_origin.is_none() {
            return;
        }
        let missing: Vec<String> = self.types.ifaces[iid.0 as usize]
            .methods
            .iter()
            .filter(|m| !self.method_map[sid.0 as usize].contains_key(&m.name))
            .map(|m| m.name.clone())
            .collect();
        for mn in missing {
            let _ = self.lookup_method(arena, sid, &mn, &[], span, false);
        }
    }

    pub(in crate::check) fn register_method_decl(&mut self, arena: &Arena, mi: usize, rn: &str, f: &FnDecl) {
        let sid = self.struct_map[mi].get(rn).copied();
        let eid = self.enum_map[mi].get(rn).copied();
        let gs = self.generic_structs[mi].get(rn);
        let ge = self.generic_enums[mi].get(rn);
        let conflict = if gs.is_some_and(|g| g.fields.iter().any(|fd| fd.name == f.name))
            || sid.is_some_and(|s| self.types.structs[s.0 as usize].field_index(&f.name).is_some())
        {
            Some("field")
        } else if ge.is_some_and(|g| g.variants.iter().any(|v| v.name == f.name))
            || eid.is_some_and(|e| self.types.enums[e.0 as usize].variant_index(&f.name).is_some())
        {
            Some("variant")
        } else {
            None
        };
        if let Some(kind) = conflict {
            self.diags.error(
                "E116",
                f.span,
                format!("method '{rn}.{}' conflicts with a {kind}. Rename either declaration", f.name),
            );
            return;
        }
        let local_params = gs.map(|g| g.type_params.as_slice()).or_else(|| ge.map(|g| g.type_params.as_slice()));
        let local_arity = if sid.is_some() || eid.is_some() { Some(0) } else { local_params.map(<[String]>::len) };
        let (recv_params, imported) = if local_arity.is_some() || f.recv_type_params.is_empty() {
            (local_arity, false)
        } else {
            // A facade signature remains registered in the facade module.
            let owner = match self.find_imported_mod_ro(mi, rn, Self::has_generic_type) {
                Ok(None) => self.find_imported_mod_ro(mi, rn, Self::has_type),
                found => found,
            };
            match owner {
                Ok(Some(owner)) => {
                    let arity = self.generic_structs[owner].get(rn).map(|g| g.type_params.len())
                        .or_else(|| self.generic_enums[owner].get(rn).map(|g| g.type_params.len()))
                        .or_else(|| (self.struct_map[owner].contains_key(rn) || self.enum_map[owner].contains_key(rn)).then_some(0));
                    (arity, true)
                }
                Ok(None) => (None, false),
                Err(_) => {
                    self.diags.error("E118", f.span, format!("ambiguous receiver type '{rn}'. Import it from one module"));
                    return;
                }
            }
        };
        let Some(want) = recv_params else {
            self.diags.error("E100", f.span, format!("unknown receiver type '{rn}'"));
            return;
        };
        let got = f.recv_type_params.len();
        if got != 0 && got != want {
            let plural = if want == 1 { "" } else { "s" };
            let repair = if !imported {
                "Match the type declaration or omit the list"
            } else if want == 0 {
                "Declare the method where the type is defined"
            } else {
                "Match the type declaration"
            };
            self.diags.error(
                "E111",
                f.span,
                format!("receiver '{rn}' expects {want} type parameter{plural}, got {got}. {repair}"),
            );
            return;
        }
        if got == 0 && let Some(params) = local_params
            && let Some(name) = inherited_param_collision(params, &f.type_params)
        {
            self.diags.error("E118", f.span,
                format!("type parameter '{name}' already belongs to the receiver. Rename the method type parameter"));
            return;
        }
        if want != 0 || !f.type_params.is_empty() {
            self.generic_methods.insert((mi, rn.to_string(), f.name.clone()), f.clone());
            return;
        }
        let id = FnId(self.fns.len() as u32);
        if let Some(sid) = sid {
            let sig = self.build_fn_sig(arena, id, mi, Some(sid), f.name.clone(), f, None);
            self.method_map[sid.0 as usize].insert(f.name.clone(), id);
            self.fns.push(sig);
            self.fn_bodies.push((id, mi, f.reqs.clone(), f.ens.clone(), f.body.clone()));
        } else if let Some(eid) = eid {
            let mut sig = self.build_fn_sig(arena, id, mi, None, f.name.clone(), f, None);
            sig.recv_enum = Some(eid);
            self.enum_method_map.insert((eid, f.name.clone()), id);
            self.fns.push(sig);
            self.fn_bodies.push((id, mi, f.reqs.clone(), f.ens.clone(), f.body.clone()));
        }
    }

    pub(in crate::check) fn lookup_enum_method(
        &mut self,
        arena: &Arena,
        eid: EnumId,
        name: &str,
        extra_args: &[TyId],
        span: Span,
        report: bool,
    ) -> Option<FnId> {
        self.mono_limit_hit = false;
        if extra_args.is_empty()
            && let Some(&fid) = self.enum_method_map.get(&(eid, name.to_string()))
        {
            return Some(fid);
        }
        if self.generic_methods.is_empty() {
            return None;
        }
        let (tmod, tname, rargs) = match &self.types.enums[eid.0 as usize].generic_origin {
            Some(o) => o.clone(),
            None => {
                (self.types.enums[eid.0 as usize].module, self.types.enums[eid.0 as usize].name.clone(), Vec::new())
            }
        };
        let tmpl = self.generic_methods.get(&(tmod, tname.clone(), name.to_string()))?.clone();
        let rparams = if tmpl.recv_type_params.is_empty() && !rargs.is_empty() {
            self.generic_enums[tmod].get(&tname).map_or_else(Vec::new, |g| g.type_params.clone())
        } else {
            tmpl.recv_type_params.clone()
        };
        let extra = self.check_type_args(name, tmpl.type_params.len(), extra_args, span, report)?;
        let key = (eid, name.to_string(), extra.to_vec());
        if let Some(&fid) = self.mono_enum_methods.get(&key) {
            return Some(fid);
        }
        if !self.check_mono_limit(&rargs, span, report) || !self.check_mono_limit(extra, span, report) {
            return None;
        }
        let mangled = if extra.is_empty() { name.to_string() } else { self.try_mangle(name, extra, span, report)? };
        if crate::check::mono_name::has_compact_fn_name_collision(&self.fns, tmod, None, Some(eid), &mangled) {
            self.mono_error(span, report, "generic specialization name fingerprint collision");
            return None;
        }
        let mut subst = Self::make_subst(&rparams, &rargs);
        subst.extend(Self::make_subst(&tmpl.type_params, extra));
        let fid = FnId(self.fns.len() as u32);
        self.mono_enum_methods.insert(key, fid);
        if extra.is_empty() {
            self.enum_method_map.insert((eid, name.to_string()), fid);
        }
        self.push_mono_fn(arena, fid, tmod, None, mangled, &tmpl, subst, span);
        self.fns[fid.0 as usize].recv_enum = Some(eid);
        Some(fid)
    }

    pub(in crate::check) fn try_enum_method_call(
        &mut self,
        ctx: &mut FnCtx,
        recv: Option<ExprId>,
        eid: EnumId,
        name: &str,
        call: &crate::check::call::CallSite<'_>,
        extra: &mut Vec<TyId>,
    ) -> Option<TyId> {
        let fid = if call.type_args.is_empty()
            && let Some(&f) = self.enum_method_map.get(&(eid, name.to_string()))
        {
            f
        } else if !call.type_args.is_empty() {
            *extra = self.resolve_type_args_ctx(call.arena, ctx, call.type_args, call.span);
            match self.lookup_enum_method(call.arena, eid, name, extra, call.span, ctx.report) {
                Some(f) => f,
                None => {
                    return self.mono_limit_hit.then(|| {
                        self.check_args_untyped(ctx, call);
                        self.types.error
                    });
                }
            }
        } else {
            if self.generic_methods.is_empty() {
                return None;
            }
            let (tmod, tname, rargs) = match &self.types.enums[eid.0 as usize].generic_origin {
                Some(o) => o.clone(),
                None => {
                    (self.types.enums[eid.0 as usize].module, self.types.enums[eid.0 as usize].name.clone(), Vec::new())
                }
            };
            let tmpl = self.generic_methods.get(&(tmod, tname.clone(), name.to_string()))?.clone();
            let inferred = if tmpl.type_params.is_empty() {
                Ok(Vec::new())
            } else {
                let rps = if tmpl.recv_type_params.is_empty() && !rargs.is_empty() {
                    self.generic_enums[tmod].get(&tname).map_or_else(Vec::new, |g| g.type_params.clone())
                } else {
                    tmpl.recv_type_params.clone()
                };
                let mut preset = Self::make_subst(&rps, &rargs);
                self.infer_call_targs(
                    ctx,
                    &tmpl.type_params,
                    (tmod, &tmpl.params),
                    call,
                    (tmpl.ret.as_ref(), tmpl.err_set.as_ref()),
                    &mut preset,
                )
            };
            let inferred = match inferred {
                Ok(args) => args,
                Err(hold) => return Some(self.probe_named_call(ctx, call, &hold, |this, args| {
                    this.lookup_enum_method(call.arena, eid, name, args, call.span, false)
                }).unwrap_or(hold.ty)),
            };
            match self.lookup_enum_method(call.arena, eid, name, &inferred, call.span, ctx.report) {
                Some(f) => f,
                None => {
                    return self.mono_limit_hit.then(|| {
                        self.check_args_untyped(ctx, call);
                        self.types.error
                    });
                }
            }
        };
        self.check_method_privacy(ctx.module, fid, name, call.span, ctx.report);
        if let Some(r) = recv {
            self.check_packed_recv(call.arena, ctx, r, call.span);
        }
        if ctx.report {
            let res = recv.map_or(ExprRes::Fn(fid), |r| ExprRes::MethodCall { recv: r, func: fid });
            self.expr_res.insert(call.callee, res.clone());
            self.expr_res.insert(call.id, res);
        }
        Some(self.finish_fn_call(ctx, fid, call))
    }
}

fn inherited_param_collision<'a>(receiver: &[String], method: &'a [String]) -> Option<&'a str> {
    if receiver.len() <= 16 || method.len() < 2 {
        return method.iter().find(|name| receiver.contains(name)).map(String::as_str);
    }
    let names: std::collections::HashSet<_> = receiver.iter().collect();
    method.iter().find(|name| names.contains(name)).map(String::as_str)
}
