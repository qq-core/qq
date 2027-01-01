# SPDX-License-Identifier: Apache-2.0
"""Track the cleanup effect of each live field after unpacking a tuple."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .cases import Case
    from .safety_cfg_cutover import ROOT, invoke
    from .scfg_test_args import parse_compilers
else:
    from cases import Case
    from safety_cfg_cutover import ROOT, invoke
    from scfg_test_args import parse_compilers


def cases():
    for left, right in (("Counted", "Plain"), ("Plain", "Counted")):
        for field, result in (("left", left), ("right", right)):
            needs_state = result == "Plain"
            for declared in ((False, True) if needs_state else (False,)):
                effect = " uses state" if declared else ""
                code = f"""mut count=0
struct Counted: n uint
struct Plain: n uint
Counted.close() uses state: count++
Plain.close(): n=0
pair() ({left},{right}): ({left}{{1}},{right}{{2}})
read() {result}{effect}:
 left,right=pair()
 return {field}
"""
                expected = "err:E105" if needs_state and not declared else "pass"
                yield Case(f"{left}_{field}_{declared}", "cap", "check", expected, code)


def main():
    compilers, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    total = passed = 0
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        for case in cases():
            source = Path(folder) / (case.name + ".qq")
            source.write_text(case.code)
            expected = [] if case.expected == "pass" else [("E105", 7, 1, 8, 2)]
            for binary in compilers:
                total += 1
                rows, _, status = invoke(binary, case, source, ROOT, ROOT, ("--no-cache",), 30, True)
                actual = [(r["code"], r["line"], r["col"], (r.get("origin") or {}).get("line"),
                           (r.get("origin") or {}).get("col")) for r in rows]
                if actual == expected and status == int(bool(expected)):
                    passed += 1
                else:
                    print("FAIL", case.name, actual, "expected", expected)
    print(f"Unpack effects passed {passed}/{total} {mode} checks")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
