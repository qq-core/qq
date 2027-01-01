#!/usr/bin/env python3
"""Verify receiver storage and cleanup diagnostics across both SCFG implementations."""
import argparse
from collections import Counter
import json
import os
from pathlib import Path
import subprocess
import tempfile

from cases import build_cases
from safety_cfg_cutover import check_report
from safety_cfg_parity import compare

ROOT = Path(__file__).resolve().parents[1]
MESSAGE = "bind the temporary receiver before calling a mutating method"
OWNER = "struct Own: n uint\nOwn.close(): _=0\n"
CASES = {
    "temporary_owned": (OWNER + "Own.next() Own { n=0; Own{} }\nf() Own: Own{}.next()\n", True),
    "bound_owned": (OWNER + "Own.next() Own { n=0; Own{} }\nf() Own { x=Own{}; x.next() }\n", False),
    "borrowed_owned": (OWNER + "Own.next() Own { n=0; Own{} }\nf(x *Own) Own: x.next()\n", False),
    "identity_owned": (OWNER + "Own.next() Own { n=0; Own{} }\nf() Own: (Own{} as Own).next()\n", True),
    "identity_branch": (OWNER + "Own.next() Own { n=0; Own{} }\n"
                        "f(b bool) Own: ((if b: Own{} else: Own{}) as Own).next()\n", True),
    "identity_try": (OWNER + "Own.next() Own { n=0; Own{} }\nmake() Own!x: Own{}\n"
                     "f() Own!x: (make()? as Own).next()\n", True),
    "identity_named": (OWNER + "Own.next() Own { n=0; Own{} }\nf() Own { x=Own{}; (x as Own).next() }\n", False),
    "identity_scalar": (OWNER + "Own.bump() uint { n++; n }\nf() uint: (Own{} as Own).bump()\n", False),
    "temporary_scalar": (OWNER + "Own.bump() uint { n++; n }\nf() uint: Own{}.bump()\n", False),
    "temporary_void": (OWNER + "Own.touch(): n=1\nf(): Own{}.touch()\n", False),
    "readonly_scalar": (OWNER + "Own.get() uint: n\nf() uint: Own{}.get()\n", False),
    "readonly_owned": (OWNER + "Own.fresh() Own: Own{}\nf() Own: Own{}.fresh()\n", False),
    "generic_owned": (OWNER + "Own.next<T>() Own { n=0; Own{} }\nf() Own: Own{}.next<uint>()\n", True),
    "temporary_close": (OWNER + "Own.end(): close()\nf(): Own{}.end()\n", True),
    "alias_close": (OWNER + "Own.end() { p=self; p.close() }\nf(): Own{}.end()\n", True),
    "bound_close": (OWNER + "Own.end(): close()\nf() { x=Own{}; x.end() }\n", False),
    "trusted": (OWNER + "Own.next() Own { n=0; Own{} }\nf() Own uses mem: trust { Own{}.next() }\n", False),
    "retained_store": (OWNER + "struct Target: p ?*uint\nOwn.send(dst *Target,p *uint): dst.p=p\n"
                       "f() { x uint=1; dst=Target{}; Own{}.send(&dst,&x) }\n", True),
    "temporary_buf_take": ('import std/str\nf() str.Buf uses alloc: str.buf_from("x").take()\n', True),
    "temporary_vec_take": ('import std/vec\nf() vec.Vec<uint> uses alloc: vec.from([1]).take()\n', True),
    "bound_buf_take": ('import std/str\nf() str.Buf uses alloc { b=str.buf_from("x"); b.take() }\n', False),
    "bound_vec_take": ('import std/vec\nf() vec.Vec<uint> uses alloc { v=vec.from([1]); v.take() }\n', False),
}
FORMATTED = {
    "named_format_fields": """mut left=""
mut right=""
show(a,b str) uses state { left=a; right=b }
main() uses alloc state: show(b=f"B{2}" a=f"A{1}")
""",
    "format_receiver_pair": """struct Pair: left,right str
Pair.put(a,b str) { left=a; right=b }
f() uint uses alloc { p=Pair{"",""}; p.put(b=f"B{2}" a=f"A{1}"); 0 }
""",
    "format_receiver_slot": """struct Pair: left,right const []byte
Pair.put(a,b const []byte): left=a
f() uint uses alloc { p=Pair{"",""}; p.put(b=f"B{2}" a=f"A{1}"); p.left.len }
""",
}
EXPLICIT_CLOSE = {"explicit_temporary_close": """mut value uint=0
struct Owner: digit uint
Owner.close() uses state: value+=digit
make(n uint) Owner: Owner{n}
borrow_value() const *uint uses state: &value
struct Result: cleanup void, pointer const *uint
method() uint uses state:
 r=Result{cleanup=make(1).close() pointer=borrow_value()}
 *r.pointer
free() uint uses state:
 r=Result{cleanup=drop_val(&make(2)) pointer=borrow_value()}
 *r.pointer
"""}
ADDRESS_MESSAGE = "cannot take address of a temporary owner (bind it first)"
ADDRESS_OWNER = """mut trace=0
struct Marker: digit uint
struct Row: left,middle,right uint
Marker.close() uses state: trace=trace*10+digit
fresh() Marker: Marker{2}
"""
ADDRESS_RESULTS = {
    "temporary_address_record": (ADDRESS_OWNER + """read(a,b const *uint) Row: Row{*a,*b,11}
f() uint uses state: read(b=&fresh().digit a=&fresh().digit).left
""", [(7, 29), (7, 46)]),
    "temporary_address_whole_owner": (ADDRESS_OWNER + """struct Reader: bias uint
Reader.read(p const *Marker) Row: Row{p.digit+bias,7,11}
f(r Reader) uint uses state: r.read(&fresh()).left
""", [(8, 37)]),
    "temporary_address_wrappers": (ADDRESS_OWNER + """read(p const *uint) ?uint!bad: *p
nest(p const *uint) ? ?uint: return none
f() ?uint!bad uses state: read(&fresh().digit)?
g() ? ?uint uses state: nest(&fresh().digit)
""", [(8, 32), (9, 30)]),
    "temporary_address_early_exit": (ADDRESS_OWNER + """read(p const *uint,n uint) Row: Row{*p,n,11}
f() uint uses state: read(&fresh().digit, if true { return 7 } else: 1).left
""", [(7, 27)]),
    "temporary_address_dispatch": ("""struct Marker: digit uint
Marker.close(): _=0
fresh() Marker: Marker{2}
struct Row: left uint
iface Reader: read(p const *uint) Row
read_mut(p *uint) Row: Row{*p}
read_const(p const *uint) Row: Row{*p}
read_opt(p ?const *uint) Row:
 if q=p: return Row{*q}
 Row{}
mut_arg() Row: read_mut(&fresh().digit)
fnptr_arg(cb fn(const *uint) Row) Row: cb(&fresh().digit)
closure_arg(cb Fn(const *uint) Row) Row: cb(&fresh().digit)
iface_arg(r Reader) Row: r.read(&fresh().digit)
cast_arg() Row: read_const(&fresh().digit as const *uint)
opt_arg() Row: read_opt(&fresh().digit)
const_arg() Row: read_const(&fresh().digit)
fnptr_fallible(cb fn(const *uint) uint!bad) uint!bad: cb(&fresh().digit)?
closure_fallible(cb Fn(const *uint) uint!bad) uint!bad: cb(&fresh().digit)?
iface Counter: count(p const *uint) uint
count_mut(p *uint) uint: *p
count_const(p const *uint) uint: *p
count_opt(p ?const *uint) uint:
 if q=p: return *q
 0
mut_scalar() uint: count_mut(&fresh().digit)
iface_scalar(r Counter) uint: r.count(&fresh().digit)
cast_scalar() uint: count_const(&fresh().digit as const *uint)
opt_scalar() uint: count_opt(&fresh().digit)
const_scalar() uint: count_const(&fresh().digit)
""", [(11, 25), (12, 43), (13, 45), (14, 33), (15, 28), (16, 25), (17, 29),
      (18, 58), (19, 60), (26, 30), (27, 39), (28, 33), (29, 30)]),
    "temporary_address_close_early_exit": (ADDRESS_OWNER + """finish(n uint,p *Marker) Row uses state:
 p.close()
 Row{n,7,11}
f() uint uses state: finish(p=&fresh() n=if true { return 7 } else: 1).left
make() Marker!bad: fresh()
success() uint!bad uses state: finish(p=&make()? n=23).left
exit() uint!bad uses state: finish(p=&make()? n=if true { return 7 } else: 1).left
""", [(9, 31), (12, 38)]),
    "temporary_address_format": ("""import std/str
struct Owner: n uint
Owner.close(): _=0
size(v *str.Buf) uint: v.len
Owner.size(v *str.Buf) uint: v.len
Owner.scalar(v *Owner) uint: v.n
finish(v *str.Buf,b uint) uint uses alloc { v.close(); b }
Owner.finish(v *str.Buf) uses alloc: v.close()
free(x uint) uint uses alloc: size(&f"{x}")
named(o *Owner,x uint) uint uses alloc: o.size(&f"{x}")
cast(x uint) uint uses alloc: Owner{}.size(&f"{x}" as *str.Buf)
plain() uint: Owner{}.scalar(&Owner{})
temporary(x uint) uint uses alloc: Owner{}.size(&f"{x}")
closed(x uint) uint uses alloc: finish(b=x v=&f"{x}")
method(o *Owner,x uint) uses alloc: o.finish(&f"{x}")
early(x uint) uint uses alloc: finish(v=&f"{x}" b=if x>0 { return 3 } else: 1)
""", [(9, 36), (10, 48), (11, 44), (12, 30)]),
    "temporary_address_allowed": (ADDRESS_OWNER + """read(p const *uint) Row: Row{*p,7,11}
finish(n uint,p *Marker) Row uses state { p.close(); Row{n,7,11} }
optional(p const *uint) ?uint: *p
fallible(p const *uint) uint!bad: *p
void_result(p const *Marker)!bad: _=p.digit
named_owner() uint uses state { m=fresh(); read(&m.digit).left }
explicit_close() uint uses state: finish(p=&fresh() n=19).left
optional_result() ?uint uses state: optional(&fresh().digit)
fallible_result() uint!bad uses state: fallible(&fresh().digit)?
fallible_void()!bad uses state: void_result(&fresh())?
""", []),
}
SLICE_RECORD = """import std/str
struct Pair:
 left []str.Buf
 right []str.Buf
count() uint uses alloc:
 rows = [str.buf_from("blue")]
 other = [str.buf_from("blue")]
 pair = Pair{rows[..], other[..]}
 text = pair.left[0].as_str()
"""
NESTING = 17

INDEXED_VIEWS = {
    "indexed_receiver_field": ("""struct Entry: data Buf
Entry.view() str: data.as_str()
struct File: entries Vec<Entry>
struct Plan: files Vec<File>
Plan.text(fi, ei uint) str: files[fi].entries[ei].view()
""", []),
    "indexed_receiver_storage": ("""struct Item: n uint
Item.address() const *uint: &n
from_pointer(items *Item[2], i uint) const *uint: (*items)[i].address()
from_slice(items []Item, i uint) const *uint: items[i].address()
from_value(items Item[2], i uint) const *uint: items[i].address()
from_local(i uint) const *uint:
 items=[Item{1},Item{2}]
 items[i].address()
from_temporary(i uint) const *uint: [Item{1},Item{2}][i].address()
from_rebound(items []Item, i uint) const *uint:
 local=[Item{1},Item{2}]
 items=local[..]
 items[i].address()
""", [("E122", 5, 1), ("E122", 6, 1), ("E122", 9, 1), ("E122", 10, 1)]),
    "indexed_receiver_mutation": ("""struct Plan: files Vec<Buf>
Plan.length(i uint) uint uses alloc:
 saved=files[i].as_str()
 files[i].push("x")
 saved.len
""", [("E130", 5, 2)]),
    "slice_under_nested_arrays": (f"""import std/str
count() uint uses alloc:
 rows = {'[' * NESTING}str.buf_from("blue"){']' * NESTING}
 items = rows[..]
 text = rows{'[0]' * NESTING}.as_str()
 items{'[0]' * NESTING}.push("!")
 text.len
""", [("E130", 7, 2)]),
    "slice_direct_array_change": ("""import std/str
count() uint uses alloc:
 rows = [str.buf_from("blue")]
 items = rows[..]
 text = items[0].as_str()
 rows[0].push("!")
 text.len
""", [("E130", 7, 2)]),
    "inline_vector_read": ("""import std/vec
import std/str
count() uint uses alloc:
 use rows = vec.new<str.Buf>()
 rows.push(str.buf_from("red"))
 text = rows.as_slice()[0].as_str()
 rows.push(str.buf_from("gold"))
 text.len
""", [("E130", 8, 2)]),
    "inline_vector_change": ("""import std/vec
import std/str
count() uint uses alloc:
 use rows = vec.new<str.Buf>()
 rows.push(str.buf_from("red"))
 text = rows[0].as_str()
 rows.as_slice()[0].push("!")
 text.len
""", [("E130", 8, 2)]),
    "forwarded_vector_read": ("""import std/vec
import std/str
relay(parts []str.Buf) []str.Buf: parts
count() uint uses alloc:
 use rows = vec.new<str.Buf>()
 rows.push(str.buf_from("red"))
 text = relay(rows.as_slice())[0].as_str()
 rows.push(str.buf_from("gold"))
 text.len
""", [("E130", 9, 2)]),
    "forwarded_array_change": ("""import std/str
relay(parts []str.Buf) []str.Buf: parts
count() uint uses alloc:
 rows = [str.buf_from("blue")]
 text = rows[0].as_str()
 relay(rows[..])[0].push("!")
 text.len
""", [("E130", 7, 2)]),
    "slice_record_change": (SLICE_RECORD + ' rows[0].push("!")\n text.len\n', [("E130", 11, 2)]),
    "slice_record_sibling": (SLICE_RECORD + ' pair.right[0].push("!")\n text.len\n', []),
    "nested_slice_receiver_cleanup": ("""import std/str
count() uint uses alloc:
 text = ""
 if true:
  rows = [[str.buf_from("green")]]
  items = rows[..]
  text = items[0][0].as_str()
 text.len
""", [("E130", 8, 2)]),
    "slice_receiver_write": ("""import std/str
count() uint uses alloc:
 rows = [str.buf_from("blue")]
 items = rows[..]
 text = rows[0].as_str()
 items[0].push("!")
 text.len
""", [("E130", 7, 2)]),
    "slice_receiver_growth": ("""import std/vec
import std/str
count() uint uses alloc:
 use rows = vec.new<str.Buf>()
 rows.push(str.buf_from("red"))
 items = rows.as_slice()
 text = items[0].as_str()
 rows.push(str.buf_from("gold"))
 text.len
""", [("E130", 9, 2)]),
    "slice_receiver_disjoint": ("""import std/str
count() uint uses alloc:
 left = [str.buf_from("one")]
 right = [str.buf_from("two")]
 items = right[..]
 text = left[0].as_str()
 items[0].push("!")
 text.len
""", []),
    "slice_vector_element_write": ("""import std/vec
import std/str
read() uint uses alloc:
 use rows=vec.new<str.Buf>()
 rows.push(str.buf_from("red"))
 items=rows.as_slice()
 text=items[0].as_str()
 rows[0].push("!")
 text.len
""", [("E130", 9, 2)]),
    "nested_vector_separate_input": ("""import std/vec
group(files const *Vec<str>,slot uint) Vec<Vec<str>> uses alloc:
 groups=vec.new<Vec<str>>()
 groups.push(vec.new<str>())
 for i..files.len:
  groups[slot].push(files[i])
 groups
""", []),
}

# A formatted push has its own call resolution but mutates the same receiver.
for kind, prefix, receiver in (
    ("param", "read_and_push(items []str.Buf, n uint) uint uses alloc:\n", "items"),
    ("self", "struct Holder:\n items []str.Buf\nHolder.read_and_push(n uint) uint uses alloc:\n", "self.items"),
    ("array", 'read(n uint) uint uses alloc:\n rows = [str.buf_from("a")]\n', "rows"),
    ("slice", 'read(n uint) uint uses alloc:\n rows = [str.buf_from("a")]\n items = rows[..]\n', "items"),
    ("vector", 'import std/vec\nread(n uint) uint uses alloc:\n'
               ' use rows = vec.new<str.Buf>()\n rows.push(str.buf_from("a"))\n', "rows"),
):
    for separate in (False, True):
        setup = ' other = [str.buf_from("b")]\n' if separate else ""
        read = "other" if separate else receiver
        source = (f"import std/str\n{prefix}{setup} text = {read}[0].as_str()\n"
                  f' {receiver}[0].push(f"{{n}}")\n text.len\n')
        name = f"indexed_format_{kind}" + ("_separate" if separate else "")
        INDEXED_VIEWS[name] = (source, [] if separate else [("E130", source.count("\n"), 2)])

MATRIX_TERMS = ("temp_branch", "temp_recv", "receiver_format", "pending_receiver",
                "projected_owner", "projected_temp")


def check(binary, source, flags, environment, cutover=False):
    mode = "--safety-cfg-cutover" if cutover else "--safety-cfg-shadow"
    process = subprocess.run([str(binary), "check", "--json", mode, *flags,
                              str(source.relative_to(ROOT))], cwd=ROOT, env=environment,
                             capture_output=True, text=True, timeout=120)
    if process.returncode not in (0, 1):
        raise AssertionError((binary, process.returncode, process.stdout, process.stderr))
    data = json.loads(process.stdout)
    if cutover:
        check_report(data, process.returncode, require_solver_work=True)
        if not data["safety_cfg_cutover"]["frontend_ok"]:
            raise AssertionError(data)
    elif "safety_cfg_shadow" not in data:
        raise AssertionError(data)
    return data


def policy_sites(data, shadow=False, source=None):
    rows = data["safety_cfg_shadow"]["findings"] if shadow else data.get("errors", [])
    return Counter((row["primary"]["line"], row["primary"]["col"]) if shadow
                   else (row["line"], row["col"])
                   for row in rows if row["code"] == "E123" and row["msg"] == MESSAGE
                   and (source is None or Path(row["file"]).name == source.name))


def primary(report, source):
    return [(e["code"], e["line"], e["col"], e["msg"]) for e in report.get("errors", [])
            if Path(e["file"]).name == source.name]


def main(argv=None):
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    parser.add_argument("--json-output", type=Path)
    args = parser.parse_args(argv)
    binaries = [(name, path.resolve()) for name, path in
                (("stage0", args.stage0), ("selfhost", args.selfhost))]
    for _, binary in binaries:
        if not binary.is_file() or not os.access(binary, os.X_OK):
            parser.error(f"compiler is not executable {binary}")
    if os.path.samefile(*(path for _, path in binaries)):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    environment = dict(os.environ, QQ_STD=str(ROOT / "std"))
    selected = [(name, source, (), reject) for name, (source, reject) in CASES.items()]
    selected.extend((name, content, (), None) for group in (FORMATTED, EXPLICIT_CLOSE)
                    for name, content in group.items())
    selected.extend((name, content, ("--no-cache",), None)
                    for name, (content, _) in ADDRESS_RESULTS.items())
    selected.extend((name, content, (), None) for name, (content, _) in INDEXED_VIEWS.items())
    forwarded = {"format_argument_external", "format_argument_forwarded", "format_argument_web"}
    selected.extend((case.name, case.code, case.check_flags, None) for case in build_cases()
                    if case.name in forwarded or any(term in case.name for term in MATRIX_TERMS))
    # A failed receiver check must not hide a retained argument, even when
    # a non-retained argument comes first in source order.
    plain = "receiver_format_unplanned"
    receiver, _ = next(code for name, code, _, _ in selected if name == plain).rsplit(".put(", 1)
    formatted = {plain: []}
    for name, operands, pos in (
        ("receiver_format_retained", 'f"k={1}",f"v={1}"', (4, 43)),
        ("receiver_format_reordered", '\n  value=f"v={1}"\n  key=f"k={1}"\n ', (6, 7)),
    ):
        selected.append((name, f"{receiver}.put({operands})\n", (), None))
        formatted[name] = [("E122", *pos)]
    rows = []
    target = ROOT / "target"
    target.mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="scfg_temp_receiver_", dir=target) as temporary:
        for name, content, flags, rejects in selected:
            source = Path(temporary) / (name + ".qq")
            source.write_text(content)
            results = {}
            cutover = {}
            issues = []
            for label, binary in binaries:
                try:
                    data = check(binary, source, flags, environment)
                    results[label] = data
                    expected, actual = policy_sites(data), policy_sites(data, True)
                    if actual != expected:
                        issues.append([label, "diagnostics", str(expected), str(actual)])
                    if name in formatted:
                        cutover[label] = check(binary, source, flags, environment, cutover=True)
                        want = [("E123", 4, 29), *formatted[name]]
                        for mode, report in (("ordinary", data), ("cutover", cutover[label])):
                            got = primary(report, source)
                            if [item[:3] for item in got] != want or got[0][3] != MESSAGE:
                                issues.append([label, mode, "formatted receiver", got])
                    elif rejects is not None:
                        if bool(expected) != rejects:
                            issues.append([label, "ordinary policy", bool(expected), rejects])
                        if not rejects and (not data["ok"] or data["safety_cfg_shadow"]["findings_count"]):
                            issues.append([label, "accepted control"])
                    if name in EXPLICIT_CLOSE:
                        cutover[label] = check(binary, source, flags, environment, cutover=True)
                        if not cutover[label]["ok"]:
                            issues.append([label, "explicit temporary close", primary(cutover[label], source)])
                    elif name in ADDRESS_RESULTS:
                        cutover[label] = check(binary, source, flags, environment, cutover=True)
                        want = [("E123", line, col, ADDRESS_MESSAGE) for line, col in ADDRESS_RESULTS[name][1]]
                        shadow = [(r["code"], r["primary"]["line"], r["primary"]["col"], r["msg"])
                                  for r in data["safety_cfg_shadow"]["findings"]]
                        for mode, got in (("ordinary", primary(data, source)), ("shadow", shadow),
                                          ("cutover", primary(cutover[label], source))):
                            if name == "temporary_address_dispatch":
                                escapes = [(line, col) for code, line, col, _ in got if code == "E122"]
                                expected_escapes = [(12, 40), (13, 42), (18, 55), (19, 57)]
                                if mode == "ordinary":
                                    expected_escapes.extend([(14, 26), (27, 31)])
                                if sorted(escapes) != sorted(expected_escapes):
                                    issues.append([label, "temporary address escape", mode, expected_escapes, escapes])
                                got = [row for row in got if row[0] != "E122"]
                            if sorted(got) != want:
                                issues.append([label, "temporary address result", mode, want, sorted(got)])
                    elif name in INDEXED_VIEWS:
                        cutover[label] = check(binary, source, flags, environment, cutover=True)
                        sites = [(row["code"], row["line"], row["col"])
                                 for row in cutover[label].get("errors", [])]
                        if sites != INDEXED_VIEWS[name][1]:
                            issues.append([label, "indexed receiver storage", sites, INDEXED_VIEWS[name][1]])
                    elif name in FORMATTED or name in forwarded:
                        cutover[label] = check(binary, source, flags, environment, cutover=True)
                        ordinary = primary(data, source)
                        found = primary(cutover[label], source)
                        count = 2 if name in {"named_format_fields", "format_receiver_pair"} else int(name != "format_argument_web")
                        if found != ordinary or [r[0] for r in found] != ["E122"] * count:
                            issues.append([label, "formatted arguments", ordinary, found])
                    # A lifetime in cutover mode cannot authorize a mutating receiver on its own.
                    elif expected or name.startswith(("bound_", "borrowed_")):
                        cutover[label] = check(binary, source, flags, environment, cutover=True)
                        sites = policy_sites(cutover[label], source=source)
                        if sites != expected:
                            issues.append([label, "cutover diagnostics", str(expected), str(sites)])
                except (AssertionError, KeyError, OSError, ValueError, subprocess.SubprocessError) as error:
                    issues.append([label, str(error)])
            if (rejects is not None or name in EXPLICIT_CLOSE) and len(results) == 2:
                try:
                    compare(*(data["safety_cfg_shadow"] for data in results.values()))
                    if any(data["safety_cfg_shadow"]["fns_widened"] for data in results.values()):
                        raise AssertionError("widened function")
                except AssertionError as error:
                    issues.append(["paired shadow", str(error)])
            rows.append(dict(case=name, ok=not issues, issues=issues, results=results, cutover=cutover))
            if issues:
                print(f"FAIL {name} {issues}")
    report = dict(ok=all(row["ok"] for row in rows), cases=len(rows), results=rows)
    if args.json_output:
        args.json_output.write_text(json.dumps(report, indent=2) + "\n")
    print(f"Temporary receiver checks {sum(row['ok'] for row in rows)}/{len(rows)} paired cases passed")
    return int(not report["ok"])


if __name__ == "__main__":
    raise SystemExit(main())
