#!/usr/bin/env python3
"""Check the cleanup site separately from later invalidated reads in both compilers."""
import argparse
from pathlib import Path
import tempfile

from cases import cleanup_alias, implicit, pending
from safety_cfg_parity import ROOT
from test_scfg_captured_close import check


AMBIGUOUS = "ambiguous cleanup target, close each owner in its own branch"


def cases():
    fixtures = {c.name: c.code for c in (*implicit.CASES, *pending.CASES, *cleanup_alias.CASES)}
    for suffix, site in (
        ("if", "p.close()"),
        ("rebind", "p.close()"),
        ("helper", "finish(p)"),
        ("expression", "finish(if b:"),
        ("return", "p.close()"),
        ("defer", "p.close()"),
        ("field", "q.close()"),
    ):
        name = "m3b_field_ambiguous_close" if suffix == "field" else "m3b_ambiguous_" + suffix
        source = fixtures[name]
        assert source.count(site) == 1, name
        yield name, source.replace(site, "@" + site), (AMBIGUOUS,)
    for suffix in ("same", "split", "field", "read", "use_field"):
        name = "m3b_refs_" + suffix
        yield name, fixtures[name], ()
    yield "same_owner_helper", fixtures["drop_helper_local_choice"], ()
    for name, close in (("deref", "(*p).close()"), ("drop", "drop_val(p)")):
        yield name, fixtures["m3b_ambiguous_if"].replace("p.close()", "@" + close), (AMBIGUOUS,)
    yield "trust_choice", fixtures["m3b_ambiguous_if"].replace("p.close()", "trust { @p.close() }"), (AMBIGUOUS,)
    yield "trust_same", fixtures["m3b_refs_same"].replace("p.close()", "trust { p.close() }"), ()

    header = """struct Owner: n uint
Owner.close(): n=0
"""
    yield "reassigned", header + """f(b bool):
 x=Owner{1}; y=Owner{2}
 p=if b: &x else: &y
 p=&y
 p.close()
 _=x.n
""", ()
    yield "external", header + """f(x,y *Owner,b bool):
 p=if b: x else: y
 p.close()
""", ()
    yield "distinct_slots", header + """finish(x,y *Owner) { x.close(); y.close() }
f():
 x=Owner{1}; y=Owner{2}
 finish(&x,&y)
""", ()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stage0", type=Path, default=ROOT / "target/release/qqc")
    parser.add_argument("--selfhost", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    binaries = args.stage0.resolve(), args.selfhost.resolve()
    if binaries[0].samefile(binaries[1]):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    examples = list(cases())
    with tempfile.TemporaryDirectory(prefix="scfg_ambiguous_") as folder:
        for case in examples:
            check(binaries, Path(folder), *case)
    print(f"Ambiguous cleanup passed for {len(examples)} paired cases")


if __name__ == "__main__":
    main()
