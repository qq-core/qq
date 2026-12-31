#!/usr/bin/env python3
"""Check the diagnostic and source locations for calls that retain a reference."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report


RECORD = "import std/str\nstruct Saved: value str\n"
SAVE = RECORD + "save(dst *Saved, value str): dst.value=value\n"
METHOD = RECORD + "Saved.save(value str): self.value=value\n"
CHAIN = RECORD + "Saved.save(value str) *Saved:\n self.value=value\n self\n"
PROBE = 'probe() uint uses alloc:\n dst=Saved{""}\n'
READ = " dst.value.len\n"
TEMP = 'str.buf_from("x")'
GLOBAL = "call may store a local reference in a global (pass a value or borrow global data)"
HINT = "cannot keep a view of a temporary owner (bind the owner first)"
CLOSED_HELP = ("save the data before the change or rebuild the view from a live owner. "
               "Copying the view keeps the same borrow")
CUTOVER = "--safety-cfg-cutover"
SHADOW = "--safety-cfg-shadow"


def cases():
    yield "chained", CHAIN + PROBE + f' dst.save({TEMP}.as_str()).save("ok")\n' + READ, [(8, 2, 8, 11)]
    two = f' dst.save({TEMP}.as_str()).save(str.buf_from("y").as_str())\n'
    yield "chained_two_owners", CHAIN + PROBE + two + READ, [(8, 2, 8, 11), (8, 2, 8, 44)]
    yield "chained_multiline", CHAIN + PROBE + f' dst.save(\n  {TEMP}.as_str(),\n ).save("ok")\n' + READ, [
        (8, 2, 9, 3)]
    yield "chained_bound", CHAIN + PROBE + f' owner={TEMP}\n dst.save(owner.as_str()).save("ok")\n' + READ, []
    yield "direct", SAVE + PROBE + f" save(&dst,{TEMP})\n" + READ, [(6, 2, 6, 12)]
    first = "first(v str, n uint) uint: v.len+n\n"
    multi_read = " first(dst.value, 1)\n"
    yield "multi_arg_read", SAVE + first + PROBE + f" save(&dst,{TEMP}.as_str())\n" + multi_read, [(7, 2, 7, 12)]
    yield "chained_multi_arg_read", CHAIN + first + PROBE + (
        f' dst.save({TEMP}.as_str()).save("ok")\n' + multi_read), [(9, 2, 9, 11)]
    branch = PROBE.replace("()", "(flag bool)")
    suffix = '.save(if flag: "a" else: "b")\n'
    yield "branch_argument", CHAIN + branch + f" dst.save({TEMP}.as_str())" + suffix + READ, [(8, 2, 8, 11)]
    yield "branch_argument_bound", CHAIN + branch + (
        f" owner={TEMP}\n dst.save(owner.as_str())" + suffix + READ), []
    yield "branch_argument_discard", CHAIN + branch.replace(" uint", "") + (
        f" dst.save({TEMP}.as_str())" + suffix + " return\n"), [(8, 2, 8, 11)]
    yield "two_views_before_branch", (
        'import std/str\nstruct Pair: left,right str\n'
        'save(dst *Pair, l,r str, n uint):\n dst.left=l\n dst.right=r\n'
        'probe(flag bool) uint uses alloc:\n dst=Pair{"" ""}\n'
        f' save(&dst, {TEMP}.as_str(), str.buf_from("y").as_str(), if flag: 1 else: 2)\n'
        ' dst.left.len+dst.right.len\n'), [(8, 2, 8, 13), (8, 2, 8, 41)]
    yield "named_multiline", SAVE + PROBE + f" save(\n  value={TEMP},\n  dst=&dst,\n )\n" + READ, [(6, 2, 7, 9)]
    yield "method", METHOD + PROBE + f" dst.save({TEMP}.as_str())\n" + READ, [(6, 2, 6, 11)]
    yield "interface", METHOD + "iface Sink: save(value str)\n" + PROBE + (
        f" sink Sink=&dst\n sink.save({TEMP})\n" + READ), [(8, 2, 8, 12)]
    yield "function_value", SAVE + PROBE + f" f=save\n f(&dst,{TEMP})\n" + READ, [(7, 2, 7, 9)]
    yield "closure", RECORD + PROBE + f" f=|v str| {{ dst.value=v }}\n f({TEMP})\n" + READ, [(6, 2, 6, 4)]
    count = RECORD + "save(dst *Saved, value str) uint:\n dst.value=value\n 1\nwrap(n uint) uint: n\n"
    yield "nested", count + PROBE + f" n=wrap(save(&dst,{TEMP}))\n n+dst.value.len\n", [(9, 9, 9, 19)]
    yield "conditional", SAVE + PROBE.replace("()", "(flag bool)") + (
        f" if flag: save(&dst,{TEMP})\n" + READ), [(6, 11, 6, 21)]
    yield "no_later_read", SAVE + PROBE.replace(" uint", "") + f" save(&dst,{TEMP})\n", [(6, 2, 6, 12)]
    yield "two_arguments", ('import std/str\nstruct Pair: left,right str\n'
                            'save(dst *Pair, l,r str):\n dst.left=l\n dst.right=r\n'
                            'probe() uint uses alloc:\n dst=Pair{"" ""}\n'
                            f' save(&dst,{TEMP},str.buf_from("y"))\n dst.left.len+dst.right.len\n'), [
                                (8, 2, 8, 12), (8, 2, 8, 30)]
    forward = "identity(v str) str: v\n"
    yield "forwarded_only", RECORD + forward + (
        f"probe() uint uses alloc:\n view=identity({TEMP}.as_str())\n view.len\n"), [(5, 7, 5, 16)]
    yield "forwarded_nested", RECORD + forward + (
        f"probe() uint uses alloc:\n view=identity(identity({TEMP}.as_str()))\n view.len\n"), [(5, 7, 5, 25)]
    yield "forwarded_store", RECORD + forward + PROBE + f" dst.value=identity({TEMP})\n" + READ, [(6, 12, 6, 21)]
    yield "forwarded_argument", SAVE + forward + PROBE + f" save(&dst,identity({TEMP}))\n" + READ, [(7, 12, 7, 21)]
    yield "bound", SAVE + PROBE + f" owner={TEMP}\n save(&dst,owner)\n" + READ, []
    yield "read_only", RECORD + f"read(v str) uint: v.len\nprobe() uint uses alloc: read({TEMP})\n", []
    yield "true_return", RECORD + f"probe() str uses alloc: {TEMP}.as_str()\n", None


def global_cases():
    # A call can store a reference without returning a value.
    save = "mut saved ?*uint\nsave(x *uint) uses state: saved=x\n"
    yield "global_alias", save + "probe() uses state:\n n=42\n q=&n\n save(q)\n", [(6, 2, 5, 4)]
    yield "global_temporary", ('import std/str\nmut saved str=""\nsave(x str) uses state: saved=x\n'
                               f'probe() uses alloc state: save({TEMP}.as_str())\n'), [(4, 27, 4, 32)]
    named = "mut saved ?*uint\nmut g uint=2\nsave(a,b *uint) uses state: saved=b\nprobe() uses state:\n n=1\n"
    yield "global_named", named + " save(b=&n,a=&g)\n", [(6, 2, 6, 9)]
    yield "global_other_slot", named + " save(b=&g,a=&n)\n", []


def receiver_case():
    # Both inputs can escape. The earlier receiver diagnostic already covers this call.
    src = """struct R: x uint
mut saved ?*uint
mut other ?*uint
R.save(y *uint) uses state:
 saved=&x
 other=y
probe() uses state:
 r=R{4}
 n=5
 r.save(&n)
"""
    msg = "method may store a reference to the local receiver in a global (use a global receiver or copy the data)"
    return "global_receiver", src, [(10, 2, 10, 2)], None, msg


def branch_cases():
    probe = SAVE + PROBE.replace("()", "(flag bool)") + ' owner=str.buf_from("local")\n'
    temp = f'  save(&dst, {TEMP}.as_str())\n'
    close = '  save(&dst, owner.as_str())\n  owner.close()\n'
    yield "branch_temp_then_local_close", probe + " if flag:\n" + temp + " else:\n" + close + READ, [(8, 3, 8, 14)], 10
    yield "branch_local_close_then_temp", probe + " if flag:\n" + close + " else:\n" + temp + READ, [(11, 3, 11, 14)], 8


def require(condition, context):
    if not condition:
        raise AssertionError(context)


def check(pair, path, flags, mode=CUTOVER, help_text=None):
    results = [subprocess.run([binary, "check", "--no-cache", *([mode] if mode else []), *flags, path.name],
                              cwd=path.parent, env={**os.environ, "QQ_STD": str(ROOT / "std")},
                              capture_output=True, timeout=30) for binary in pair]
    a, b = results
    require(a.returncode == b.returncode, (path, mode, flags, a, b))
    if "--json" in flags:
        left, right = (json.loads(r.stdout) for r in results)
        if mode == SHADOW:
            left_report = left.pop("safety_cfg_shadow")
            right_report = right.pop("safety_cfg_shadow")
            require(left == right and left_report["findings"] == right_report["findings"], (
                path, left, right, left_report["findings"], right_report["findings"]))
            return a, left, left_report["findings"]
        # JSON object key order can differ when a diagnostic has a timeline.
        timeline = any("timeline" in row for row in left.get("errors", []))
        require(a.stderr == b.stderr and (left == right if timeline else a.stdout == b.stdout), (
            path, mode, a.stderr, b.stderr, left.get("errors"), right.get("errors")))
        return a, left
    # Stage 0 adds source excerpts to the same error and note lines in plain mode.
    def diagnostic_lines(result):
        return [line for line in (result.stdout + result.stderr).decode().splitlines()
                if line.startswith(f"{path.name}:")]
    if flags:
        require((a.stdout, a.stderr) == (b.stdout, b.stderr), (path, flags, a, b))
    else:
        require(diagnostic_lines(a) == diagnostic_lines(b), (path, a, b))
        if help_text is not None:
            for result in results:
                lines = (result.stdout + result.stderr).decode().splitlines()
                require([line for line in lines if line.startswith("help: ")] == ["help: " + help_text],
                        (path, lines))
    return a


def location(path, line, col):
    return dict(file=path.name, line=line, col=col)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", required=True, type=Path)
    parser.add_argument("--selfhost", required=True, type=Path)
    args = parser.parse_args()
    pair = args.stage0.resolve(), args.selfhost.resolve()
    if pair[0].samefile(pair[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    count = 0
    all_cases = [(*case, None, HINT) for case in cases()] + [(*case, HINT) for case in branch_cases()]
    all_cases.extend((*case, None, GLOBAL) for case in global_cases())
    all_cases.append(receiver_case())
    with tempfile.TemporaryDirectory(prefix="qq-retained-call-") as folder:
        for name, text, sites, owner_line, message in all_cases:
            path = Path(folder) / (name + ".qq")
            path.write_text(text, encoding="utf-8")
            result, data = check(pair, path, ["--json"])
            require(not result.stderr, (name, result.stderr))
            check_report(data, result.returncode, require_solver_work=True)
            errors = data.get("errors", [])
            fail = sites != []
            require((result.returncode, data["ok"]) == (int(fail), not fail), (name, errors))
            if sites is None:
                require(len(errors) == 1 and errors[0]["code"] == "E122"
                        and "returned view" in errors[0]["msg"], (name, errors))
            else:
                expected = [dict(level="error", code="E122", **location(path, line, col), msg=message,
                                 mutation=location(path, line, 2 if name == "nested" or name.startswith(
                                     "forwarded_") else col), binding=location(path, arg_line, arg_col))
                            for line, col, arg_line, arg_col in sites]
                if owner_line is not None:
                    expected.append(dict(level="error", code="E130", **location(path, 12, 2),
                                         msg="use of view after owner was closed", help=CLOSED_HELP,
                                         binding=location(path, owner_line, 14),
                                         mutation=location(path, owner_line + 1, 3),
                                         timeline=[dict(kind=kind, **location(path, line, col))
                                                   for kind, line, col in (
                                                       ("owner_created", 6, 2),
                                                       ("borrow_origin", owner_line, 14),
                                                       ("borrow_end", owner_line + 1, 3),
                                                       ("conflict_op", 12, 2))]))
                require(errors == expected, (name, errors, expected))

            shadow, legacy, findings = check(pair, path, ["--json"], SHADOW)
            ordinary, default = check(pair, path, ["--json"], "")
            require((shadow.returncode, legacy) == (ordinary.returncode, default), (name, legacy, default))
            projected = [dict(level="error", code=row["code"], **row["primary"], msg=row["msg"],
                              binding=row["origin"], mutation=row["invalidation"]) for row in findings]
            # Shadow findings carry locations. The full comparison above checks the timeline and help.
            error_sites = [{k: v for k, v in row.items() if k not in ("timeline", "help")} for row in errors]
            require(projected == error_sites, (name, projected, error_sites))
            if owner_line is not None or name in (
                    "nested", "chained", "chained_two_owners", "chained_multi_arg_read", "branch_argument", "global_alias"):
                for flags in ([], ["--compact"]):
                    result = check(pair, path, flags, help_text=CLOSED_HELP if owner_line is not None else None)
                    output = (result.stdout + result.stderr).decode()
                    require(result.returncode == 1 and output.count("E122") == len(sites), (flags, output))
                    if not flags and owner_line is None:
                        notes = [line for line in output.splitlines() if ": note: " in line]
                        expected = [f"{path.name}:9:2: note: borrow invalidated here"] if name == "nested" else []
                        expected.extend(f"{path.name}:{row}:{col}: note: borrow starts here"
                                        for _, _, row, col in sites)
                        require(notes == expected, (name, notes, expected))
                    if owner_line is not None:
                        require(output.count("E130") == 1 and "use of view after owner was closed" in output,
                                (name, flags, output))
                    for line, col, arg_line, arg_col in sites:
                        require(message in output and f"{line}:{col}" in output and
                                f"{arg_line}:{arg_col}" in output, (flags, output))
            count += 1
    print(f"Retained call diagnostics passed {count}/{count} paired default, shadow and cutover cases")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
