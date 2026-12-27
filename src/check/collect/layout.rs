use super::*;

impl Checker<'_> {
    pub(in crate::check) fn layout_struct(&mut self, arena: &Arena, sid: StructId, mi: usize, fields: &[FieldDecl], subst: Option<&FxMap<String, TyId>>, report: bool) -> bool {
        let info = &self.types.structs[sid.0 as usize];
        if info.opaque { return false; }
        let packed = info.packed;
        let (mut off, mut max_align, mut infos, mut ovf) = (0u64, 1u64, Vec::with_capacity(fields.len()), false);
        for f in fields {
            let ty = self.resolve_type_impl(arena, mi, &f.ty, f.span, subst, report);
            let fl = self.types.layout(ty);
            let fa = if packed { 1 } else { fl.align.max(1) };
            off = align_up(off, fa);
            if f.is_pkg { self.pkg_fields.insert((sid, infos.len())); }
            if f.readonly { self.readonly_fields.insert((sid, infos.len())); }
            infos.push(StructFieldInfo { name: f.name.clone(), ty, offset: off });
            match off.checked_add(fl.size) { Some(n) if n <= MAX_TYPE_BYTES => off = n, _ => { ovf = true; off = MAX_TYPE_BYTES; } }
            max_align = max_align.max(fa);
        }
        let sz = if packed { off } else { align_up(off, max_align) };
        if report && (ovf || sz > MAX_TYPE_BYTES) {
            let s = &self.types.structs[sid.0 as usize];
            let nm = s.generic_origin.as_ref().map_or(&s.name, |(_, name, _)| name);
            self.diags.error("E117", self.struct_spans[sid.0 as usize], format!("struct '{nm}' exceeds maximum size of 1 GiB"));
        }
        let layout = Layout { size: if ovf || sz > MAX_TYPE_BYTES { 0 } else { sz }, align: max_align };
        let cur = &mut self.types.structs[sid.0 as usize];
        let changed = cur.layout != layout || cur.fields.len() != infos.len()
            || cur.fields.iter().zip(&infos).any(|(a, b)| a.ty != b.ty || a.offset != b.offset);
        (cur.fields, cur.layout) = (infos, layout);
        changed
    }

    pub(in crate::check) fn layout_enum(&mut self, arena: &Arena, eid: EnumId, mi: usize, variants: &[EnumVariant], subst: Option<&FxMap<String, TyId>>, report: bool) -> bool {
        let is_tagged = variants.iter().any(|v| !v.fields.is_empty());
        let tag_sz = if !is_tagged { 4 } else if variants.len() <= 256 { 1 } else if variants.len() <= 65536 { 2 } else { 4 };
        let (mut resolved, mut max_align) = (Vec::with_capacity(variants.len()), tag_sz);
        for v in variants {
            let mut rfs = Vec::with_capacity(v.fields.len());
            for f in &v.fields {
                let ty = self.resolve_type_impl(arena, mi, &f.ty, f.span, subst, report);
                max_align = max_align.max(self.types.layout(ty).align.max(1));
                rfs.push((f.name.clone(), ty));
            }
            resolved.push(rfs);
        }
        let (mut max_end, mut vinfos, mut ovf) = (tag_sz, Vec::with_capacity(variants.len()), false);
        for (v, rfs) in variants.iter().zip(resolved) {
            let (mut off, mut vfs) = (tag_sz, Vec::with_capacity(rfs.len()));
            for (fname, ty) in rfs {
                let fl = self.types.layout(ty);
                off = align_up(off, fl.align.max(1));
                vfs.push((fname, ty, off));
                match off.checked_add(fl.size) { Some(n) if n <= MAX_TYPE_BYTES => off = n, _ => { ovf = true; off = MAX_TYPE_BYTES; } }
            }
            if !vfs.is_empty() { max_end = max_end.max(off); }
            vinfos.push(EnumVariantInfo { name: v.name.clone(), fields: vfs });
        }
        let align = if is_tagged { max_align } else { 4 };
        let sz = if is_tagged { align_up(max_end, align) } else { 4 };
        if report && (ovf || sz > MAX_TYPE_BYTES) {
            let e = &self.types.enums[eid.0 as usize];
            let nm = e.generic_origin.as_ref().map_or(&e.name, |(_, name, _)| name);
            self.diags.error("E117", self.enum_spans[eid.0 as usize], format!("enum '{nm}' exceeds maximum size of 1 GiB"));
        }
        let layout = Layout { size: if ovf || sz > MAX_TYPE_BYTES { 4 } else { sz }, align };
        let cur = &mut self.types.enums[eid.0 as usize];
        let changed = cur.layout != layout || cur.is_tagged != is_tagged || cur.variants.len() != vinfos.len()
            || cur.variants.iter().zip(&vinfos).any(|(a, b)| a.fields.len() != b.fields.len() || a.fields.iter().zip(&b.fields).any(|(x, y)| x.1 != y.1 || x.2 != y.2));
        (cur.is_tagged, cur.variants, cur.layout) = (is_tagged, vinfos, layout);
        changed
    }
}
