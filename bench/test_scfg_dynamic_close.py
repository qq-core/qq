#!/usr/bin/env python3
"""Check cleanup targets in stable and overwritten indexed pointer tables."""
import argparse
from pathlib import Path
import tempfile

from cases import Case
from safety_cfg_cutover import ROOT, invoke


HEADER = """struct Owner: n uint
Owner.close(): n=0
f(i uint):
 x=Owner{1}; y=Owner{2}
"""
AMBIGUOUS = "ambiguous cleanup target, close each owner in its own branch"
CLOSED = "use of closed/freed value"


def check(binaries, folder, name, body, message=""):
    source = HEADER + body
    expected = [("E123", line, text.index("@") + 1, message)
                for line, text in enumerate(source.splitlines(), 1) if "@" in text]
    source = source.replace("@", "")
    (folder / "main.qq").write_text(source, encoding="utf-8")
    case = Case(name, "temporal", "check", "err:E123" if expected else "pass", source)
    markers = []
    for binary in binaries:
        rows, marker, status = invoke(binary, case, "main.qq", folder, ROOT, (), 120, True)
        actual = [(d["code"], d["line"], d["col"], d["msg"]) for d in rows]
        assert actual == expected, (binary, name, actual, expected)
        assert marker["frontend_ok"] and status == int(bool(expected)), (binary, name, marker, status)
        markers.append(marker)
    assert markers[0] == markers[1], (name, markers)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    cases = (
        ("distinct", " p=[&x,&y]\n @p[i].close()\n", AMBIGUOUS),
        ("single", " p=[&x]\n p[i].close()\n _=@x.n\n", CLOSED),
        ("literal", " p=[&x,&y]\n p[0].close()\n _=y.n\n", ""),
        ("overwritten", " p=[&x,&y]\n p[1]=p[0]\n p[i].close()\n", ""),
        ("copied_after_overwrite", " p=[&x,&y]\n p[1]=p[0]\n q=p\n q[i].close()\n", ""),
    )
    with tempfile.TemporaryDirectory(prefix="scfg_dynamic_close_") as folder:
        for case in cases:
            check(binaries, Path(folder), *case)
    print(f"Dynamic indexed close passed for {len(cases)} paired cases")


if __name__ == "__main__":
    main()
