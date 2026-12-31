pub(super) fn emit_rodata(s: &mut String, data: &[u8]) {
    s.push_str(super::layout::STATIC);
    s.push_str("const _Alignas(16) uint8_t qq_rodata[]=");
    if data.is_empty() {
        s.push_str("{0};\n");
        return;
    }
    emit_c_bytes(s, data);
    s.push_str(";\n");
}

pub(super) fn emit_c_bytes(s: &mut String, data: &[u8]) {
    s.push('"');
    let mut col = 0usize;
    for &b in data {
        if col >= 120 {
            s.push_str("\"\n\"");
            col = 0;
        }
        match b {
            b'\\' => { s.push_str("\\\\"); col += 2; }
            b'"' => { s.push_str("\\\""); col += 2; }
            b'?' => { s.push_str("\\?"); col += 2; }
            b'\n' => { s.push_str("\\n"); col += 2; }
            b'\r' => { s.push_str("\\r"); col += 2; }
            b'\t' => { s.push_str("\\t"); col += 2; }
            32..=126 => { s.push(b as char); col += 1; }
            _ => {
                // 3-digit octal never consumes a following hex digit (unlike \xHH).
                s.push('\\');
                s.push((b'0' + ((b >> 6) & 7)) as char);
                s.push((b'0' + ((b >> 3) & 7)) as char);
                s.push((b'0' + (b & 7)) as char);
                col += 4;
            }
        }
    }
    s.push('"');
}

#[test]
fn test_emit_rodata_escapes_octal_trigraphs_and_wraps() {
    let mut empty = String::new();
    emit_rodata(&mut empty, &[]);
    assert_eq!(empty, "static const _Alignas(16) uint8_t qq_rodata[]={0};\n");

    let mut out = String::new();
    emit_rodata(&mut out, b"a\x005\x01a??=\"\\\n\r\t\xff");
    assert_eq!(
        out,
        "static const _Alignas(16) uint8_t qq_rodata[]=\"a\\0005\\001a\\?\\?=\\\"\\\\\\n\\r\\t\\377\";\n"
    );

    let mut wrapped = String::new();
    emit_rodata(&mut wrapped, &[b'x'; 130]);
    assert!(wrapped.contains("\"\n\""));
}
