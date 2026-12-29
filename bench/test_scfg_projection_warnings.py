#!/usr/bin/env python3
"""Check temporary owner warnings independently of solver errors and active leak flags."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

if __package__:
    from .cases import Case, build_cases
    from .safety_cfg_cutover import ROOT, invoke, signature
else:
    from cases import Case, build_cases
    from safety_cfg_cutover import ROOT, invoke, signature


def check(binary, case, source, enabled):
    flags = ("--warn-leaks",) if enabled else ()
    rows, _, status = invoke(binary, case, source, source.parent, ROOT, flags, 30, True)
    leaks = [row for row in rows if row["code"] == "E131"]
    errors = [row for row in rows if row["level"] == "error"]
    if any(row["level"] != "warning" for row in leaks):
        raise AssertionError((case.name, leaks))
    return (status, signature(errors, source.parent)), leaks


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    cases = {case.name: case for case in build_cases()}
    owner = """struct Handle: n uint, text str
Handle.close(): n=0
make(n uint) Handle: Handle{n,"hello"}
"""
    cases["index_direct"] = Case("index_direct", "projection", "check", "pass", owner + "f(): _=make(1).text[0]\n")
    cases["length_lifted"] = Case("length_lifted", "projection", "check", "pass", owner + """
struct Box: rows Handle[2]
box() Box: Box{[make(1),make(2)]}
width() ?uint: (box() as ?Box)?.rows[0].text.len
""")
    cases["length_borrowed"] = Case("length_borrowed", "projection", "check", "warn:E131", owner + """width(b bool) uint:
 keep=[make(1),make(2)]
 (if b: keep else: [make(3),make(4)])[0].text.len
""")
    cases["tail_defer"] = Case("tail_defer", "projection", "check", "warn:E131", owner + "f():\n defer: _=make(4).text\n _=make(5).text\n")
    membership = owner + """Handle.view() str: text
left() bool: make(1).view() in "hello","world"
right() bool: "hello" in "world",make(2).view()
"""
    cases["membership"] = Case("membership", "projection", "check", "pass", membership)
    getter = owner + "Handle.view() str: text\n"
    effects = getter + """read(s str) byte: s[0]
bump(s str) byte uses mem: s[0]
relay(s str) byte uses mem: bump(s)
plain() byte: read(make(1).view())
raw() byte uses mem: bump(make(2).view())
wrapped() byte uses mem: relay(make(3).view())
"""
    cases["getter_effects"] = Case("getter_effects", "projection", "check", "warn:E131", effects)
    indirect = getter + "f(cb fn(str) str) str: cb(make(1).view())\n"
    cases["getter_return"] = Case("getter_return", "projection", "check", "err:E122", indirect)
    iface = """import std/str
iface Inspect: get() uint
struct Item: value uint
Item.get() uint: value
struct Owner: text str.Buf, item Inspect, field Item
Owner.close() uses alloc: text.close()
make(i *Item) Owner uses alloc: Owner{str.buf_from("abc"), i, Item{1}}
"""
    cases["iface_value"] = Case("iface_value", "projection", "check", "err:E116", iface + """Owner.get() uint: field.value
f(i *Item) uint uses alloc: (make(i) as Inspect).get()
""")
    cases["iface_named"] = Case("iface_named", "projection", "check", "pass", iface + "f(i *Item) uint uses alloc { own=make(i); own.item.get() }\n")
    format_owner = """import std/str
struct Owner: text str
Owner.close(): text=""
make() Owner: Owner{"same"}
Owner.view() str: text
struct Buffer: text str.Buf
Buffer.close() uses alloc: text.close()
wrap() Buffer uses alloc: Buffer{str.buf_from("ok")}
"""
    cases["push_getter"] = Case("push_getter", "projection", "check", "pass", format_owner + 'f(b *str.Buf) uses alloc: b.push(f"{make().view()}")\n')
    cases["push_field"] = Case("push_field", "projection", "check", "warn:E131", format_owner + 'f(b *str.Buf) uses alloc: b.push(f"{wrap().text}")\n')
    array_owner = """import std/str
struct Row: cells byte[2]
struct Pack: row Row, text str.Buf
Pack.close() uses alloc: text.close()
make() Pack uses alloc: Pack{Row{cells=[1,2]}, str.buf_from("ok")}
"""
    cases["length_mixed"] = Case("length_mixed", "projection", "check", "pass", array_owner + """f(b bool) uint uses alloc:
 keep=make()
 (if b: keep else: make()).row.cells.len
""")
    cases["length_opaque"] = Case("length_opaque", "projection", "check", "warn:E131", array_owner + """unknown(b bool, x,y Pack) Pack uses alloc state: if b: x else: y
f(b,c bool) uint uses alloc state:
 keep=make()
 (if b {if c: unknown(c,make(),make()) else: make()} else: keep).row.cells.len
""")
    consumers = {"iface_value", "iface_named", "push_getter", "push_field", "length_mixed", "length_opaque"}
    fields = {"projection_field_length", "projection_field_length_effect", "projection_field_length_frame", "projection_field_length_frame_limit"}
    ordinary_cases = consumers | fields | {"index_direct", "length_lifted", "length_borrowed", "tail_defer", "membership", "getter_effects"}
    # An enclosing scalar read or immediate borrow can cover several projections.
    expected = {
        **dict.fromkeys(sorted(fields), ()), "length_lifted": (), "length_borrowed": ((6, 20),),
        "iface_value": ((9, 30),),
        "iface_named": (),
        "push_getter": (),
        "push_field": ((9, 37),),
        "length_mixed": (),
        "length_opaque": ((9, 15),),
        "index_direct": (), "tail_defer": ((5, 11), (6, 4)), "membership": (),
        "getter_effects": ((9, 27), (10, 32)), "getter_return": ((5, 27),),
        "projection_slice_read_clean": (), "projection_view_arg_warning": (),
        "ownership_par_client_temp_immediate": (), "array_len_choice_warning": (),
        "m3b_pending_storage_fresh": (), "array_projection_cleanup_no_warning": (),
        "m3b_discard_projection": ((10, 19),), "m3b_projection_set": ((9, 6),),
        "ownership_par_client_temp_compound": ((6, 12),), "array_len_choice_unknown": ((15, 39),),
        "iteration_view_non_tail_control": ((15, 11), (16, 11), (17, 11)),
        "m3b_pending_storage_early_copy": ((6, 47),), "m3b_pending_index_view": ((3, 24),),
    }
    with tempfile.TemporaryDirectory() as directory:
        for name, locations in expected.items():
            case = cases[name]
            source = Path(directory) / (name + ".qq")
            source.write_text(case.code, encoding="utf-8")
            reports = []
            for binary in binaries:
                base, unrequested = check(binary, case, source, False)
                active, leaks = check(binary, case, source, True)
                if base != active or unrequested:
                    raise AssertionError((name, base, active, unrequested))
                report = signature(leaks, source.parent)
                if name in ordinary_cases:
                    errors = (case.expected[4:],) * case.min_count if case.expected.startswith("err:") else ()
                    command = [binary, "check", "--json", "--warn-leaks", source]
                    checked = subprocess.run(command, capture_output=True, timeout=30)
                    ordinary = json.loads(checked.stdout)
                    ordinary_errors = tuple(row["code"] for row in ordinary.get("errors", []))
                    if checked.returncode != bool(errors) or ordinary_errors != errors or active[0] != bool(errors):
                        raise AssertionError((name, binary, ordinary, active))
                    if name in fields and signature(ordinary.get("errors", []), source.parent) != active[1]:
                        raise AssertionError((name, binary, ordinary, active))
                    if signature(ordinary.get("warnings", []), source.parent) != report:
                        raise AssertionError((name, binary, ordinary, leaks))
                reports.append((active, report))
            if reports[0] != reports[1]:
                raise AssertionError((name, reports))
            if tuple(sorted((row["line"], row["col"]) for row in leaks)) != locations:
                raise AssertionError((name, leaks, locations))
    print(f"{len(expected)} paired projection warning cases passed with and without --warn-leaks")


if __name__ == "__main__":
    main()
