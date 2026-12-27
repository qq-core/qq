use crate::check::Checked;
use crate::types::TyId;

impl Checked {
    pub(super) fn fmt_const_val(&self, ty: TyId, val: u64) -> String {
        if ty == self.types.str_ {
            let bytes = self.const_strs.get(val as usize).map_or(&[][..], Vec::as_slice);
            let utf8 = std::str::from_utf8(bytes).is_ok();
            let mut s = String::from("\"");
            for &b in bytes {
                match b {
                    b'\n' => s.push_str("\\n"), b'\r' => s.push_str("\\r"), b'\t' => s.push_str("\\t"),
                    b'\0' => s.push_str("\\0"), b'"' => s.push_str("\\\""), b'\\' => s.push_str("\\\\"),
                    0x20..=0x7e => s.push(b as char),
                    128..=255 if utf8 => {}
                    _ => s.push_str(&format!("\\x{b:02x}")),
                }
            }
            if utf8 && bytes.iter().any(|&b| b >= 128) {
                s.clear(); s.push('"');
                for ch in std::str::from_utf8(bytes).unwrap_or("").chars() {
                    match ch {
                        '\n' => s.push_str("\\n"), '\r' => s.push_str("\\r"), '\t' => s.push_str("\\t"),
                        '\0' => s.push_str("\\0"), '"' => s.push_str("\\\""), '\\' => s.push_str("\\\\"),
                        c if (c as u32) < 0x20 || c as u32 == 0x7f => s.push_str(&format!("\\x{:02x}", c as u32)),
                        c => s.push(c),
                    }
                }
            }
            s.push('"');
            return s;
        }
        if self.types.is_float(ty) { format!("{}", f64::from_bits(val)) }
        else if ty == self.types.bool_ { if val != 0 { "true" } else { "false" }.into() }
        else if self.types.is_signed(ty) { format!("{}", val as i64) }
        else { format!("{val}") }
    }
}
