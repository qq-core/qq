"""Check inferred cleanup signatures at every automatic use site."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_globals import run
else:
    from test_scfg_cutover_globals import run


RETURN = "automatic cleanup requires 'close()' to return void"
ERROR = "automatic cleanup requires an infallible 'close()'"
BOX = """struct Box<T>: value T
Box<T>.close(): value
"""


def probes():
    locals_ = """main():
 @b=Box<uint>{1}
 @c=Box<uint>{2}
 _=b.value+c.value
"""
    yield BOX + locals_, RETURN
    yield BOX.replace("): value", "): _=value") + locals_.replace("@", ""), ""
    yield BOX.replace("): value", "): check(value)?") + """check<T>(n T):
 if n==0: fail empty
main(): _=@Box<uint>{1}.value
""", ERROR

    # Each generated helper must check the methods it calls.
    yield BOX + """struct Record<T>: boxes Box<T>[2]
main():
 @r=Record<uint>{[Box<uint>{1},Box<uint>{2}]}
 _=r.boxes[0].value
""", RETURN
    yield BOX + """struct Outer<T>: n T
Outer<T>.close():
 @b=Box<T>{n}
 _=b.value
main():
 x=Outer<uint>{1}
 _=x.n
""", RETURN
    yield BOX + "mut n=@Box<uint>{1}.value\nmain(): _=1\n", RETURN
    yield BOX + "main():\n b=Box<uint>{1}\n _=b.close()\n", ""


def check(compiler, entry, source, message):
    wanted = [("E116", n, row.index("@") + 1, message)
              for n, row in enumerate(source.splitlines(), 1) if "@" in row]
    entry.write_text(source.replace("@", ""), encoding="utf-8")
    for mode in ("--no-cache", "--safety-cfg-cutover"):
        status, report = run(compiler, entry, mode)
        rows = report.get("errors", [])
        actual = [(e["code"], e["line"], e["col"], e["msg"]) for e in rows]
        if (actual != wanted or status != int(bool(wanted)) or report["ok"] != (not wanted)
                or any((entry.parent / e["file"]).resolve() != entry for e in rows)):
            raise AssertionError((source, mode, wanted, actual, status))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    compiler = parser.parse_args().qq.resolve()
    cases = list(probes())
    with tempfile.TemporaryDirectory(prefix="qq-close-") as tmp:
        entry = Path(tmp).resolve() / "main.qq"
        for source, message in cases:
            check(compiler, entry, source, message)
    print(f"{len(cases) * 2} inferred cleanup checks passed")


if __name__ == "__main__":
    main()
