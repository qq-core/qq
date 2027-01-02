#!/usr/bin/env python3
"""Check which call operand can be retained in a global."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import invoke, signature
from safety_cfg_parity import ROOT, compare, run
from test_scfg_retained_call_diagnostic import GLOBAL

SAVE = """mut saved ?*uint=none
struct R: x uint
R.save() uses state: saved=&x
mut stable=R{2}
"""
OUTER = "struct Outer: r R\n"
LINK = "struct Link: r *R\n"
FACTORY = "f() uses state:\n "
RETURN = "returned view escapes local or temporary storage"
GROUP = "keep(p *uint) uses state: saved=p\nf(cb fn(*uint)) uses state:\n x=1; "
LINKS = SAVE + """struct Links: left, right *uint
mut saved_links ?Links=none
mut other=0
publish(v Links) uses state: saved_links=v
keep(v *uint) uses state: saved=v
"""
FIELD = FACTORY + "x=1; a=Links{&other,&stable.x}; a.left=&x; "
# Only Selfhost follows dependencies copied into individual fields at cutover.
CLEANUP = """struct Entry: send Fn(const **uint) bool,prev,next const **uint
Entry.close(): _=send(next)
struct Batch: entry Entry
flush(send Fn(const **uint) bool,incoming const **uint) bool:
 value uint=5
 ptr=&value
 """
# Ordinary checking reports overlapping receiver fields. Cutover tracks each array element.
INDEXED = """const PICK=1
struct Entry: left,right const **uint
struct Holder: emit Fn(const **uint) bool,rows Entry[2],offset uint
Holder.close(): _=emit(rows[PICK].left)
checkpair(emit Fn(const **uint) bool,base const **uint,ix uint) bool:
 value uint=2
 ptr=&value
 """
VARIABLE = INDEXED.replace("[PICK]", "[offset]")
SELFHOST = (
    ("record_field", FIELD + "publish(a)", "publish(", "&x", LINKS),
    ("record_sibling", FIELD + "keep(a.right)", "", "", LINKS, False),
    ("buffer_field", """struct RawBuf: p *byte, n uint
extern stash(r RawBuf) uses mem
f() uses alloc mem:
 b=str.buf_from("local")
 stash(RawBuf{p=b.ptr n=b.len})""", "stash(", "b.ptr", "import std/str\n", True),
    ("cleanup_end_input", "item=Batch{Entry{send,incoming,&ptr}}; return true", "item=", "&ptr", CLEANUP, True),
    ("cleanup_end_other", "item=Batch{Entry{send,&ptr,incoming}}; return true", "", "", CLEANUP, True),
    ("cleanup_through_input", "item=Entry{send,incoming,&ptr}; link=&item; link.close(); return true",
     "link.close()", "&ptr", CLEANUP, True),
    ("cleanup_through_other", "item=Entry{send,&ptr,incoming}; link=&item; link.close(); return true",
     "", "", CLEANUP, True),
    ("cleanup_replace_input", "item=Entry{send,incoming,&ptr}; item=Entry{send,incoming,incoming}; return true",
     "item=", "&ptr", CLEANUP, True),
    ("cleanup_replace_other", "item=Entry{send,&ptr,incoming}; item=Entry{send,incoming,incoming}; return true",
     "", "", CLEANUP, True),
    ("cleanup_discard_input", "_=Entry{send,incoming,&ptr}; return true", "Entry{", "&ptr", CLEANUP, True),
    ("cleanup_discard_other", "_=Entry{send,&ptr,incoming}; return true", "", "", CLEANUP, True),
    ("cleanup_index", "h=Holder{emit,[Entry{base,base},Entry{&ptr,base}],ix}; return true",
     "h=", "&ptr", INDEXED, False),
    ("cleanup_index_other", "h=Holder{emit,[Entry{&ptr,base},Entry{base,base}],ix}; return true",
     "", "", INDEXED, False),
    ("cleanup_variable", "h=Holder{emit,[Entry{base,base},Entry{&ptr,base}],ix}; return true",
     "h=", "&ptr", VARIABLE, False),
    ("cleanup_variable_other", "h=Holder{emit,[Entry{base,base},Entry{&ptr,base}],ix}; return true",
     "", "", VARIABLE.replace("].left", "].right"), False),
)
CASES = (
    ("interface_argument", "iface Sink: put(p *uint) uses state\nf(s Sink) uses state:\n x=1; s.put(&x)", "s.put", "&x"),
    # Two calls on the same line must keep the first site and its binding.
    ("direct_first", GROUP + "keep(&x); cb(&x)", "keep(", "&x"),
    ("callback_first", GROUP + "cb(&x); keep(&x)", "cb(", "&x"),
    ("temporary_argument", 'f(cb fn(str)) uses alloc:\n cb(str.repeat("a",1).as_str())', "cb(", "str.repeat", "import std/str\n"),
    ("returned_local", "f() *uint { x=1; &x }", "f()", "&x", SAVE, False, RETURN),
    ("temporary", FACTORY + "R{2}.save()", "R{2}"),
    ("parameter", "f(r R) uses state: r.save()", "r.save"),
    ("pointer_parameter", "f(r *R) uses state: r.save()", ""),
    ("projected_alias", OUTER + FACTORY + "o=Outer{R{1}}; p=&o; p.r.save()", "p.r.save"),
    ("projected_argument", OUTER + "f(o Outer) uses state:\n p=&o; p.r.save()", "p.r.save"),
    ("stable_projection", OUTER + "mut s=Outer{R{0}}\n" + FACTORY + "p=&s; (*p).r.save()", ""),
    ("indirect_field", LINK + FACTORY + "r=R{2}; l=Link{&r}; p=&l; p.r.save()", "p.r.save"),
    ("pointer_field", LINK + "f(l Link) uses state: l.r.save()", ""),
    ("returned_pointer", "id(r *R) *R: r\nf(r R) uses state: id(&r).save()", "id(&r)"),
    ("global_alias", FACTORY + "p=&stable; p.save()", ""),
    ("move_capture", "f() uses alloc state:\n r=R{1}; h=move || { r.save() }; h()", "h()"),
    ("move_global", "f() uses alloc state:\n h=move || { stable.save() }; h()", ""),
    ("interface_scalar_relay", """iface Work: exec() uint uses state
R.exec() uint uses state { saved=&x; x }
relay(w Work) Work: w
f() uint uses state:
 r=R{1}; w=relay(&r as Work); w.exec()""", "w.exec"),
    ("interface_scalar_join", """iface Work: exec() uint uses state
R.exec() uint uses state { saved=&x; x }
f(flag bool, incoming Work) uint uses state:
 r=R{1}
 w Work=if flag: (&r as Work) else: incoming
 w.exec()""", "w.exec"),
    ("interface_copy_branch_argument", """iface Work: exec(n uint) uses mem
dispatch(src Work, short bool) uses mem:
 w=src
 w.exec(if short: 1 else: 2)""", ""),
)


def check_case(binaries, folder, name, body, site, origin="", prelude=SAVE, ordinary_ok=None,
               message=GLOBAL, *, selfhost=False):
    source = prelude + body + "\n"
    (folder / "main.qq").write_text(source)
    expected = [("E122", len(source.splitlines()), source.splitlines()[-1].index(site) + 1)] if site else []
    case = Case(name, "temporal", "check", "err:E122" if site else "pass", source)
    expected_ok = not site if ordinary_ok is None else ordinary_ok
    pair, diagnostics = [], []
    for binary in binaries:
        report, _ = run(binary, "main.qq", expected_ok, cwd=folder)
        found = [(d["code"], d["primary"]["line"], d["primary"]["col"]) for d in report["findings"]]
        pair.append(report)
        if not selfhost and found != expected:
            raise AssertionError((name, binary, found, expected))
        if selfhost and binary == binaries[0]:
            continue
        rows, marker, rc = invoke(binary, case, "main.qq", folder, ROOT, (), 120, require_solver_work=True)
        actual = [(d["code"], d["line"], d["col"]) for d in rows]
        if rc != int(bool(site)) or not marker["frontend_ok"] or actual != expected:
            raise AssertionError((name, binary, actual, expected))
        diagnostics.append(signature(rows, folder))
        if origin:
            binding = (len(source.splitlines()), source.splitlines()[-1].index(origin) + 1)
            position = rows[0]["binding"]["line"], rows[0]["binding"]["col"]
            if (position, rows[0]["msg"]) != (binding, message):
                raise AssertionError((name, binary, position, binding, rows[0]["msg"], message))
    compare(*pair)
    if not selfhost and diagnostics[0] != diagnostics[1]:
        raise AssertionError((name, diagnostics))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = (args.stage0.resolve(), args.selfhost.resolve())
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="receiver_global_", dir=ROOT / "target") as folder:
        for case in CASES:
            check_case(binaries, Path(folder), *case)
        for case in SELFHOST:
            check_case(binaries, Path(folder), *case, selfhost=True)
    print(f"Call storage checked for {len(CASES)} paired and {len(SELFHOST)} Selfhost cases")


if __name__ == "__main__":
    main()
