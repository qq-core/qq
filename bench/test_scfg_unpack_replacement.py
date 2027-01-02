"""A tuple write closes live owners after evaluating all right-hand operands."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .scfg_test_args import parse_compilers
    from .cases import Case
    from .safety_cfg_cutover import ROOT, check_expectation, invoke
else:
    from scfg_test_args import parse_compilers
    from cases import Case
    from safety_cfg_cutover import ROOT, check_expectation, invoke


def fixtures():
    owners = """mut g=0
mut h=0
struct A: n uint
A.close() uses state: g+=n
struct B: n uint
B.close() uses state: h+=n
"""
    for slot, values in (("g", "A{3},y"), ("h", "x,B{4}")):
        for borrowed in ("g", "h"):
            yield owners + f"""run(x A,y B) (A,B) uses state:
 p=&{borrowed}
 x,y=({values})
 _=*p
 (x,y)
""", slot == borrowed

    # The right-hand moves empty the old slots before either write.
    for params, values in (("x A", "A{3},x"), ("x A,y A", "y,x")):
        yield owners + f"""run({params}) (A,A) uses state:
 p=&g
 x,y=({values})
 _=*p
 (x,y)
""", False


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    with tempfile.TemporaryDirectory() as folder:
        path = Path(folder) / "main.qq"
        for index, (code, closes) in enumerate(fixtures(), 1):
            path.write_text(code, encoding="utf-8")
            case = Case(path.stem, "temporal", "check", "err:E130" if closes else "pass", code)
            for compiler in binaries:
                rows, _, status = invoke(compiler, case, path, ROOT, ROOT, (), 30, True)
                check_expectation(case, rows, status)
                if closes:
                    row, = rows
                    sites = [(entry["kind"], entry["line"], entry["col"]) for entry in row["timeline"]]
                    expected = [("borrow_origin", 8, 2), ("borrow_end", 9, 2), ("conflict_op", 10, 5)]
                    if sites != expected:
                        raise AssertionError((code, sites))
    print(f"{index} {mode} tuple replacement cases passed")


if __name__ == "__main__":
    main()
