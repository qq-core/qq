use std::fmt::Write;
use std::ops::Range;

const MIN_SPLIT_BYTES: usize = 512 * 1024;
const MIN_SPLIT_FUNCTIONS: usize = 16;
pub(super) const STATIC: &str = "static ";
fn qualifier(inline: bool) -> &'static str { if inline { "static inline " } else { STATIC } }

// Only the emitter knows where it is safe to change linkage and move a definition.
pub(crate) struct Unit<S = String> {
    pub(super) source: S,
    pub(super) layout: Layout,
}

#[derive(Default)]
pub(super) struct Layout {
    args: Option<Range<usize>>,
    rodata: Option<Range<usize>>,
    globals: Option<(Range<usize>, u32)>,
    declarations: Vec<Function>,
    bodies: Vec<Function>,
}

pub(super) struct Function {
    span: Range<usize>,
    inline: bool,
}

impl Function {
    pub(super) fn len(&self) -> usize { self.span.len() }

    pub(super) fn external<'a>(&self, source: &'a str) -> &'a str {
        &source[self.span.start + qualifier(self.inline).len()..self.span.end]
    }

    fn in_header(&self, keep_inline: bool) -> bool { self.inline && keep_inline }
}

impl Unit {
    pub(super) fn new(count: usize) -> Self {
        Self {
            source: String::with_capacity(count * 256 + 2048),
            layout: Layout {
                declarations: Vec::with_capacity(count),
                bodies: Vec::with_capacity(count),
                ..Layout::default()
            },
        }
    }

    pub(super) fn declare(&mut self, inline: bool, signature: impl FnOnce(&mut String)) {
        let start = self.source.len();
        self.source.push_str(qualifier(inline));
        signature(&mut self.source);
        self.layout.declarations.push(Function { span: start..self.source.len(), inline });
        self.source.push_str(";\n");
    }

    pub(super) fn declaration_count(&self) -> usize { self.layout.declarations.len() }

    // Only the function spans move. Storage precedes the insertion point.
    pub(super) fn insert_helpers(&mut self, helpers: &str) {
        if helpers.is_empty() { return; }
        let layout = &mut self.layout;
        let Some(first) = layout.declarations.first() else { return; };
        self.source.insert_str(first.span.start, helpers);
        for f in layout.declarations.iter_mut().chain(&mut layout.bodies) {
            f.span.start += helpers.len();
            f.span.end += helpers.len();
        }
    }

    pub(super) fn define(&mut self, index: usize, body: impl FnOnce(&mut String)) {
        let decl = &self.layout.declarations[index];
        let start = self.source.len();
        self.source.extend_from_within(decl.span.clone());
        body(&mut self.source);
        self.layout.bodies.push(Function { span: start..self.source.len(), inline: decl.inline });
    }
}

pub(super) struct Split<'a> {
    pub(super) hdr: String,
    pub(super) fns: Vec<&'a Function>,
    pub(super) tail: usize,
}

impl Layout {
    pub(super) fn emit_args(&mut self, s: &mut String) {
        let start = s.len();
        s.push_str("static int qq_argc; static char **qq_argv;\n");
        self.args = Some(start..s.len());
    }

    pub(super) fn emit_rodata(&mut self, s: &mut String, data: &[u8]) {
        let start = s.len();
        super::rodata::emit_rodata(s, data);
        self.rodata = Some(start..s.len());
    }

    pub(super) fn emit_globals(&mut self, s: &mut String, size: u32) {
        let start = s.len();
        let _ = writeln!(s, "{STATIC}_Alignas(16) uint8_t qq_globals[{size}];");
        self.globals = Some((start..s.len(), size));
    }

    // Write large initializers directly to the primary unit, never to the common header.
    pub(super) fn write_storage(&self, s: &mut String, source: &str) {
        if self.args.is_some() { s.push_str("int qq_argc; char **qq_argv;\n"); }
        if let Some(r) = &self.rodata { s.push_str(&source[r.start + STATIC.len()..r.end]); }
        if let Some((r, _)) = &self.globals { s.push_str(&source[r.start + STATIC.len()..r.end]); }
    }

    pub(super) fn split(&self, source: &str, opt: &str) -> Option<Split<'_>> {
        if source.len() < MIN_SPLIT_BYTES || self.bodies.len() < MIN_SPLIT_FUNCTIONS { return None; }
        let tail = self.bodies.last()?.span.end;
        if tail == source.len() { return None; }
        let keep_inline = opt != "0";
        let fns: Vec<_> = self.bodies.iter().filter(|f| !f.in_header(keep_inline)).collect();
        if fns.len() < MIN_SPLIT_FUNCTIONS { return None; }

        let mut hdr = String::new();
        let mut pos = 0;
        if let Some(r) = &self.args {
            hdr.push_str(&source[pos..r.start]);
            hdr.push_str("extern int qq_argc; extern char **qq_argv;\n");
            pos = r.end;
        }
        if let Some(r) = &self.rodata {
            hdr.push_str(&source[pos..r.start]);
            hdr.push_str("extern const uint8_t qq_rodata[];\n");
            pos = r.end;
        }
        if let Some((r, size)) = &self.globals {
            hdr.push_str(&source[pos..r.start]);
            let _ = writeln!(hdr, "extern uint8_t qq_globals[{size}];");
            pos = r.end;
        }
        hdr.push_str(&source[pos..self.declarations.first()?.span.start]);
        for decl in &self.declarations {
            if decl.in_header(keep_inline) {
                hdr.push_str(&source[decl.span.clone()]);
            } else {
                hdr.push_str("extern ");
                hdr.push_str(decl.external(source));
            }
            hdr.push_str(";\n");
        }
        for f in &self.bodies {
            if f.in_header(keep_inline) { hdr.push_str(&source[f.span.clone()]); }
        }
        Some(Split { hdr, fns, tail })
    }
}

#[test]
fn split_preserves_declaration_order_and_moves_only_inline_bodies() {
    // Declarations and definitions can have different orders. Keep the header independent
    // of identifier spelling, signature wrapping and the text inside large initializers.
    let mut unit = Unit::new(17);
    unit.layout.emit_args(&mut unit.source);
    unit.layout.emit_rodata(&mut unit.source, &vec![b'x'; MIN_SPLIT_BYTES]);
    unit.layout.emit_globals(&mut unit.source, 16);
    for i in 0..17 {
        unit.declare(i == 0, |s| write!(s, "int\nworker_{i}(void)").unwrap());
    }
    for i in (0..17).rev() {
        unit.define(i, |s| writeln!(s, " {{ return {i}; }}").unwrap());
    }
    let helper = "static inline int helper(void) { return 1; }\n";
    unit.insert_helpers(helper);
    assert!(unit.layout.split(&unit.source, "0").is_none());
    let main = "int main(void) { return worker_0(); }\n";
    unit.source.push_str(main);
    let plain = unit.layout.split(&unit.source, "0").unwrap();
    let opt = unit.layout.split(&unit.source, "2").unwrap();
    for split in [&plain, &opt] {
        assert_eq!(split.hdr.matches(helper).count(), 1);
        assert_eq!(&unit.source[split.tail..], main);
    }
    assert_eq!(plain.fns.len(), 17);
    assert_eq!(opt.fns.len(), 16);
    assert!(plain.hdr.contains("extern int\nworker_0(void);\nextern int\nworker_1(void);"));
    assert_eq!(plain.fns[0].external(&unit.source), "int\nworker_16(void) { return 16; }\n");
    assert!(opt.hdr.ends_with("static inline int\nworker_0(void) { return 0; }\n"));
    assert!(opt.hdr.contains("extern int qq_argc; extern char **qq_argv;\n"));
    assert!(opt.hdr.contains("extern const uint8_t qq_rodata[];\nextern uint8_t qq_globals[16];\n"));
    let mut storage = String::new();
    unit.layout.write_storage(&mut storage, &unit.source);
    assert!(storage.starts_with("int qq_argc; char **qq_argv;\nconst _Alignas(16) uint8_t qq_rodata[]="));
    assert!(storage.ends_with("\";\n_Alignas(16) uint8_t qq_globals[16];\n"));
}
