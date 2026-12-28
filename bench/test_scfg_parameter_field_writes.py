#!/usr/bin/env python3
"""Check interprocedural writes to inline storage at arbitrary parameter and field indices."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .safety_cfg_cutover import Case, GateError, ROOT, invoke, signature
else:
    from safety_cfg_cutover import Case, GateError, ROOT, invoke, signature


ROW = "struct Row: left,right,spare uint[2]\n"
UPDATE = "update(tag uint,r *Row): r.right=[3,4]\n"
CALLER = """read(r *Row,tag uint) uint:
 keep=r.left[:]
 update(tag,r)
 keep[0]
main() int:
 r=Row{}
 read(&r,0) as int
"""
PAIR = "struct Pair: left,right uint[2]\n"
NESTED = PAIR + "struct Row: cell Pair\n"


def cases():
    yield "second_parameter", ROW + UPDATE + CALLER, False
    generic = UPDATE.replace("update(tag uint", "update<T>(tag T")
    yield "explicit_generic_parameter", ROW + generic + CALLER.replace("update(tag,r)", "(update<uint>)(tag,r)"), False
    yield "local_address", ROW + UPDATE + """main() int:
 r=Row{}
 keep=r.left[:]
 update(0,&r)
 keep[0] as int
""", False
    branches = """update(tag uint,r *Row):
 if tag==0: r.right=[3,4]
 else: r.spare=[5,6]
"""
    yield "branch_siblings", ROW + branches + CALLER, False
    yield "branch_observed", ROW + branches.replace("r.spare", "r.left") + CALLER, True
    yield "same_field", ROW + UPDATE.replace("r.right", "r.left") + CALLER, True
    yield "whole_record", ROW + branches.replace("r.spare=[5,6]", "*r=Row{}") + CALLER, True
    nested = UPDATE.replace("r.right", "r.cell.right")
    nested_caller = CALLER.replace("r.left", "r.cell.left")
    yield "nested_sibling", NESTED + nested + nested_caller, False
    yield "nested_ancestor", NESTED + nested.replace("r.cell.right=[3,4]", "r.cell=Pair{}") + nested_caller, True
    projected = "relay(tag uint,r *Row): update(r=&r.cell,tag=tag)\n"
    projected_update = UPDATE.replace("*Row", "*Pair") + projected
    projected_caller = nested_caller.replace(" update(tag,r)", " relay(tag,r)")
    yield "projected_sibling", NESTED + projected_update + projected_caller, False
    yield "projected_observed", NESTED + projected_update + projected_caller.replace("cell.left", "cell.right"), True
    for width in (63, 127):
        padding = ",".join(f"f{i}" for i in range(width - 1))
        wide = f"struct Row: left uint[2],{padding} uint,right,spare uint[2]\n"
        if width == 63:
            relay = "relay(r *Row,tag uint): update(r=r,tag=tag)\n"
            yield "wide_named_relay", wide + UPDATE + relay + CALLER.replace(" update", " relay").replace("relay(tag,r)", "relay(r,tag)"), False
        else:
            yield "wide_branch_siblings", wide + branches + CALLER, False
            yield "wide_observed", wide + branches + CALLER.replace("r.left", "r.right"), True
    row_padding = ",".join(f"f{i}" for i in range(63))
    pair_padding = ",".join(f"p{i}" for i in range(126))
    wide_projected = f"struct Pair: left uint[2],{pair_padding} uint,right uint[2]\nstruct Row: {row_padding} uint,cell Pair\n"
    yield "wide_projected_sibling", wide_projected + projected_update + projected_caller, False
    yield "wide_projected_observed", wide_projected + projected_update + projected_caller.replace("cell.left", "cell.right"), True
    padding = ",".join(f"p{i}" for i in range(67))
    arguments = "0," * 67
    wide_slots = f"""update({padding} uint,x,y *Row):
 x.right=[3,4]
 y.left=[5,6]
"""
    wide_call = CALLER.replace(" update(tag,r)", f" other=Row{{}}\n update({arguments}y=&other,x=r)")
    yield "wide_slots_named", ROW + wide_slots + wide_call, False
    yield "wide_slots_observed", ROW + wide_slots + wide_call.replace("r.left", "r.right"), True
    yield "unstable_binding", ROW + """update(tag uint,r *Row):
 other=Row{}
 if tag==0: r=&other
 r.right=[3,4]
""" + CALLER, True
    yield "late_forwarded_whole_record", ROW + """update(tag uint,r *Row):
 r.right=[3,4]
 relay(r)
relay(r *Row): replace(r)
replace(r *Row): *r=Row{}
""" + CALLER, True
    yield "mixed_local_pointer", ROW + """update(tag uint,r *Row):
 r.right=[3,4]
 alias=r
 alias.left=[5,6]
""" + CALLER, True
    wide_fields = "struct Row: " + ",".join(f"field{i}" for i in range(9)) + " uint[2]\n"
    stores = "".join(f" r.field{i}=[3,4]\n" for i in range(9))
    yield "write_path_budget", wide_fields + "update(tag uint,r *Row):\n" + stores + CALLER.replace(
        "r.left", "r.field8"), True
    yield "mixed_indirect_storage", """struct Row: left,right uint[2],link *uint[2]
update(tag uint,r *Row):
 r.right=[3,4]
 *r.link=[5,6]
""" + CALLER.replace("r.left[:]", "(*r.link)[:]").replace(
        " r=Row{}", " a=[1,2]\n r=Row{left=[0,0] right=[0,0] link=&a}"), True


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    passed = total = 0
    with tempfile.TemporaryDirectory(prefix="scfg_parameter_field_writes_") as folder:
        directory = Path(folder)
        for name, source, rejects in cases():
            total += 1
            filename = name + ".qq"
            (directory / filename).write_text(source, encoding="utf-8")
            fixture = Case(name, "scfg", "check", "err:E130" if rejects else "pass", source)
            line = next(i for i, text in enumerate(source.splitlines(), 1) if text.startswith(" keep[0]"))
            expected = [("E130", line, 2)] if rejects else []
            try:
                pair = [invoke(binary, fixture, filename, directory, ROOT, ("--no-cache",), 60,
                               require_solver_work=True)[0] for binary in binaries]
                observed = [[(row["code"], row["line"], row["col"]) for row in rows] for rows in pair]
                if observed != [expected, expected] or any(
                    row["level"] != "error" or (directory / row["file"]).resolve() != directory / filename
                    for rows in pair for row in rows
                ) or signature(pair[0], directory) != signature(pair[1], directory):
                    raise GateError(f"expected {expected}, Stage 0 {observed[0]}, Selfhost {observed[1]}")
            except (GateError, OSError) as error:
                print(f"FAIL {name} {error}")
                continue
            passed += 1
    print(f"Parameter field writes passed {passed}/{total} paired cases")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
