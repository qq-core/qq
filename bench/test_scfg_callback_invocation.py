#!/usr/bin/env python3
"""Check indirect callback invocation effects in both SCFG implementations."""
from collections import Counter
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from safety_cfg_cutover import ROOT, check_report


LOCK_VIEW_RETURN = """import std/par
import std/str

main() uses alloc io sync:
 b=str.buf_from("x")
 sl=par.shared_lock(b)
 view=sl.with(|p| p.as_str())
 print_u(view.len)
"""
LOCK_RESULT_SITES = {
    "shared_lock_with_view_return": (7, 7),
    "shared_lock_with_pointer_return": (5, 4),
    "shared_lock_with_mut_pointer_return": (5, 4),
}
LOCK_RESULT_MESSAGE = ("view of locked data escapes the SharedLock callback. "
                       "Return a scalar or make an owned copy inside the callback")

CASES = {
    "scalar_field_result": ("""struct Box: op fn() bool
f(b Box) bool: b.op()
via_result(b Box) ?bool:
 value=b.op()
 value
via_function(b Box) bool:
 op=b.op
 op()
""", []),
    "callback_stack_escape": ("""_run_cb(p *byte, f Fn(*byte)):
 f(p)

_make_ptr(out **byte):
 arr byte[64]
 arr[0] = 65
 _run_cb(&arr[0], |q| { *out = q })

main() uses io:
 dummy byte = 0
 p *byte = &dummy
 _make_ptr(&p)
 print_u(*p as uint)
""", [("E122", 7)]),
    "shared_lock_mutate_capture": ("""import std/par

main() uses alloc io sync:
 sl = par.shared_lock(77 as uint)
 dummy uint = 0
 escaped *uint = &dummy
 sl.mutate(|p| { escaped = p })
 sl.close()
 *escaped = 99
 print_u(*escaped)
""", [("E130", 7), ("E130", 9), ("E130", 10)]),
    "shared_lock_with_mut_capture": ("""import std/par

main() uses alloc io sync:
 sl = par.shared_lock(77 as uint)
 dummy uint = 0
 escaped *uint = &dummy
 _ = sl.with_mut(|p| { escaped = p; 0 as uint })
 sl.close()
 *escaped = 99
 print_u(*escaped)
""", [("E130", 7), ("E130", 9), ("E130", 10)]),
    "shared_lock_with_view_return": (LOCK_VIEW_RETURN, [("E122", 7), ("E134", 7)]),
    "shared_lock_with_owned_copy": (
        LOCK_VIEW_RETURN.replace("view=sl.with(|p| p.as_str())",
                                 "use view=sl.with(|p| str.buf_from(p.as_str()))"), []),
    "shared_lock_with_pointer_return": ("""import std/par

main() uses alloc io sync:
 sl=par.shared_lock(77 as uint)
 p=sl.with(|x| x)
 print_u(*p)
""", [("E122", 5), ("E134", 5)]),
    "shared_lock_with_mut_pointer_return": ("""import std/par

main() uses alloc io sync:
 sl=par.shared_lock(77 as uint)
 p=sl.with_mut(|x| x)
 print_u(*p)
""", [("E122", 5), ("E134", 5)]),
    "shared_lock_with_external_view_return": ("""import std/par
import std/str

main() uses alloc io sync:
 b=str.buf_from("outside")
 sl=par.shared_lock(77 as uint)
 view=sl.with(|p| b.as_str())
 print_u(view.len)
""", [("E134", 7)]),
    "shared_lock_with_scalar_return": ("""import std/par

main() uses alloc io sync:
 sl=par.shared_lock(77 as uint)
 value=sl.with(|x| *x)
 print_u(value)
""", []),
}


def receiver_cases():
    for name, decl, setup, receiver, left, right in (
        ("local", "", "", "a", "a", "b"),
        ("pointer", "", "p=&a", "p", "a", "b"),
        ("interface", "iface CounterView: read(f Fn(uint) uint) uint", "p CounterView=&a", "p", "a", "b"),
        ("field", "struct Pair: x,y Meter", "m=Pair{a,b}\n p=&m", "p.x", "m.x", "m.y"),
        ("pointer_field", "struct Pair: x,y *Meter", "m=Pair{&a,&b}\n p=&m", "p.x", "a", "b"),
    ):
        for target, conflict in ((left, True), (right, False)):
            source = f"""struct Meter: value uint
{decl}
Meter.read(f Fn(uint) uint) uint: f(1)+value
score() uint:
 a=Meter{{2}}
 b=Meter{{3}}
 {setup}
 op Fn(uint) uint = |n| {{ {target}.value=n; n }}
 {receiver}.read(op)
"""
            expected = [("E132", source.count("\n"))] if conflict else []
            yield f"receiver_{name}_{'same' if conflict else 'other'}", (source, expected)

    for target, conflict in (("a", True), ("b", False)):
        source = f"""struct Meter: value uint
struct Pair: ptr *Meter, op Fn(uint) uint
Pair.read(f Fn(uint) uint) uint: f(1)+ptr.value
score() uint:
 a=Meter{{2}}
 b=Meter{{3}}
 op Fn(uint) uint = |n| {{ {target}.value=n; n }}
 pair=Pair{{&a,op}}
 pair.read(pair.op)
"""
        expected = [("E132", source.count("\n"))] if conflict else []
        yield f"receiver_sibling_{target}", (source, expected)

        source = f"""import std/str
struct Label: text str
Label.read(f Fn(uint) uint uses alloc,n uint) uint uses alloc: f(n)+text.len
score() uint uses alloc:
 use a=str.buf_new()
 use b=str.buf_new()
 item=Label{{a.as_str()}}
 p=&item
 op Fn(uint) uint uses alloc = |n| {{ {target}.push("sky"); n }}
 p.read(n=1,f=op)
"""
        expected = [("E132", source.count("\n"))] if conflict else []
        yield f"receiver_view_{target}", (source, expected)


CASES.update(receiver_cases())


def check(binary: Path, path: Path) -> Counter:
    relative = path.relative_to(ROOT)
    process = subprocess.run(
        [str(binary), "check", "--json", "--safety-cfg-cutover", str(relative)],
        cwd=ROOT,
        env=dict(os.environ, QQ_STD=str(ROOT / "std")),
        capture_output=True,
        text=True,
        timeout=120,
    )
    data = json.loads(process.stdout)
    rows = check_report(data, process.returncode, require_solver_work=True)
    rows = [row for row in rows if row["file"] == str(relative)]
    if site := LOCK_RESULT_SITES.get(path.stem):
        actual = [(row["line"], row["col"], row["msg"]) for row in rows if row["code"] == "E122"]
        if actual != [(*site, LOCK_RESULT_MESSAGE)]:
            raise AssertionError((binary, path.stem, actual))
    return Counter((row["code"], row["line"]) for row in rows)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, required=True)
    parser.add_argument("--selfhost", type=Path, required=True)
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if os.path.samefile(*binaries):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    (ROOT / "target").mkdir(exist_ok=True)
    failures = 0
    with tempfile.TemporaryDirectory(prefix="scfg_callback_", dir=ROOT / "target") as folder:
        for name, (source, expected) in CASES.items():
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            reports = [check(binary, path) for binary in binaries]
            matched = all(report == Counter(expected) for report in reports)
            matched &= reports[0] == reports[1]
            if not matched:
                failures += 1
                print("FAIL", name, "expected", sorted(expected), "got", [sorted(r.items()) for r in reports])
            else:
                print("PASS", name, "local", sorted(reports[0].items()))
    print(f"Callback invocation cutover passed {len(CASES) - failures}/{len(CASES)} paired cases")
    return int(failures != 0)


if __name__ == "__main__":
    raise SystemExit(main())
