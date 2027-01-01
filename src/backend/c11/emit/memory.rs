use super::{Ctx, LK, Local, push_u64};

pub(super) fn emit_addr(s: &mut String, ctx: &mut Ctx<'_>, d: Local, off: u32, zero: &str, pre: &str) {
    ctx.emit_def(s, d, LK::Ptr, |_, out| {
        if off == 0 {
            out.push_str(zero);
        } else {
            out.push_str(pre);
            push_u64(out, u64::from(off));
            out.push_str("])");
        }
    });
}

pub(super) fn emit_memop(s: &mut String, ctx: &mut Ctx<'_>, dst: Local, src: Option<Local>, len: Local) {
    if ctx.is_zero(len) {
        return;
    }
    s.push(' ');
    if ctx.info.const_val[len.0 as usize].is_none() {
        s.push_str("if (");
        ctx.write_val(s, LK::Int, len);
        s.push_str(") ");
    }
    if let Some(sr) = src {
        s.push_str("memmove(");
        ctx.write_val(s, LK::Ptr, dst);
        s.push(',');
        ctx.write_val(s, LK::Ptr, sr);
    } else {
        s.push_str("memset(");
        ctx.write_val(s, LK::Ptr, dst);
        s.push_str(",0");
    }
    s.push_str(",(size_t)");
    ctx.write_val(s, LK::Int, len);
    s.push_str(");\n");
}

fn access(bytes: u8, kind: LK) -> (LK, &'static str, &'static str, &'static str) {
    match (bytes, kind) {
        (8, LK::F64) => (LK::F64, "(*(const qq_f64t*)(", "*(qq_f64t*)(", ")="),
        (4, LK::F32) => (LK::F32, "(*(const qq_f32t*)(", "*(qq_f32t*)(", ")="),
        (1, _) => (LK::Int, "((uint64_t)*(const uint8_t*)(", "*(uint8_t*)(", ")=(uint8_t)"),
        (2, _) => (LK::Int, "((uint64_t)*(const qq_u16*)(", "*(qq_u16*)(", ")=(uint16_t)"),
        (4, _) => (LK::Int, "((uint64_t)*(const qq_u32*)(", "*(qq_u32*)(", ")=(uint32_t)"),
        _ => (LK::Int, "(*(const qq_u64*)(", "*(qq_u64*)(", ")="),
    }
}

pub(super) fn emit_load(
    s: &mut String,
    ctx: &mut Ctx<'_>,
    dst: Local,
    addr: Local,
    bytes: u8,
    volatile: bool,
    mmio: bool,
) {
    let di = dst.0 as usize;
    if volatile {
        ctx.emit_call(s, Some(dst), Some(LK::Int), true, |c, out| {
            out.push_str(if mmio { "qq_mld" } else { "qq_vld" });
            out.push(char::from(b'0' + bytes));
            out.push('(');
            c.write_val(out, LK::Ptr, addr);
            out.push(')');
        });
    } else if ctx.info.is_emitted(dst) {
        let (sk, pre, _, _) = access(bytes, ctx.info.kind[di]);
        ctx.emit_def(s, dst, sk, |c, out| {
            out.push_str(pre);
            c.write_val(out, LK::Ptr, addr);
            out.push_str("))");
        });
    }
}

pub(super) fn emit_store(
    s: &mut String,
    ctx: &mut Ctx<'_>,
    addr: Local,
    val: Local,
    bytes: u8,
    volatile: bool,
    mmio: bool,
) {
    s.push(' ');
    if volatile {
        s.push_str(if mmio { "qq_mst" } else { "qq_vst" });
        s.push(char::from(b'0' + bytes));
        s.push('(');
        ctx.write_val(s, LK::Ptr, addr);
        s.push(',');
        ctx.write_val(s, LK::Int, val);
        s.push_str(");\n");
    } else {
        let (want, _, ty, cast) = access(bytes, ctx.kind_of(val));
        s.push_str(ty);
        ctx.write_val(s, LK::Ptr, addr);
        s.push_str(cast);
        ctx.write_val(s, want, val);
        s.push_str(";\n");
    }
}

pub(super) fn write_ptr_off(c: &mut Ctx<'_>, out: &mut String, base: Local, off: Local, is_sub: bool) {
    if c.is_zero(off) {
        c.write_val(out, LK::Ptr, base);
        return;
    }
    if is_sub {
        c.used.ptr_sub = true;
        out.push_str("qq_ptr_sub(");
    } else {
        c.used.ptr_add = true;
        out.push_str("qq_ptr_add(");
    }
    c.write_val(out, LK::Ptr, base);
    out.push(',');
    c.write_val(out, LK::Int, off);
    out.push(')');
}

pub(super) fn allocation_offset(
    c: &mut Ctx<'_>, out: &mut String, base: Local, off: Local, w: super::super::ptr_params::Window,
) {
    c.used.extent = true;
    let extent = |c: &mut Ctx<'_>, s: &mut String| {
        s.push_str("(QQ_EXTENT(");
        c.write_val(s, LK::Ptr, base);
        s.push_str(")>>");
        push_u64(s, w.shift);
        s.push(')');
    };
    // Unknown extents fold to zero. With a known size, the usual
    // access stays inside the allocation.
    out.push_str("(!QQ_UNLIKELY(!(");
    c.write_val(out, LK::Int, w.index);
    out.push('<');
    if let Some((row, limit)) = w.row {
        c.write_val(out, LK::Int, limit);
        out.push_str("&&");
        c.write_val(out, LK::Int, limit);
        out.push_str("<=");
        extent(c, out);
        out.push_str("&&");
        c.write_val(out, LK::Int, row);
        out.push_str("<=");
        extent(c, out);
        out.push('-');
        c.write_val(out, LK::Int, limit);
    } else {
        extent(c, out);
    }
    out.push_str("))?");
    c.write_val(out, LK::Ptr, base);
    out.push('+');
    c.write_val(out, LK::Int, off);
    out.push_str(":(uint8_t*)(uintptr_t)(");
    c.write_val(out, LK::Int, base);
    out.push('+');
    c.write_val(out, LK::Int, off);
    out.push_str("))");
}
