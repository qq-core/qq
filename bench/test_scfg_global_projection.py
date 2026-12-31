"""Check cleanup of a scalar projected from a deeply nested record at global scope."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_globals import run
else:
    from test_scfg_cutover_globals import run


def examples():
    lines = ["mut seen=0", "struct Leaf: n uint", "Leaf.close() uses state: seen+=n"]
    ty, literal, path = "Leaf", "Leaf{1}", ".n"
    for i in range(10):
        name = f"Layer{i}"
        lines.append(f"struct {name}: part {ty}")
        ty, literal, path = name, f"{name}{{{literal}}}", ".part" + path
    lines.append(f"struct Pair: left {ty},right {ty}")
    record = f"Pair{{right={literal},left={literal}}}"
    lines.append(f"make() Pair: {record}")
    for base in (record, "make()"):
        yield "\n".join([*lines, f"mut value={base}.left{path}", ""]), len(lines) + 1


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, required=True)
    compiler = parser.parse_args().qq.resolve()
    with tempfile.TemporaryDirectory(prefix="qq-projection-") as work:
        entry = Path(work) / "main.qq"
        for source, line in examples():
            entry.write_text(source, encoding="utf-8")
            for mode in ("--no-cache", "--safety-cfg-cutover"):
                status, data = run(compiler, entry, mode)
                rows = data.get("errors", [])
                sites = [(e["code"], e["line"], e["col"]) for e in rows]
                if status != 1 or data.get("warnings") or sites != [("E105", line, 1)]:
                    raise AssertionError((mode, source, data))
                origin = rows[0]["origin"]
                if (origin["line"], origin["col"], origin["reason"], origin["chain"]) != (
                        line, 11, "implicit cleanup of 'Pair' requires state", []):
                    raise AssertionError((mode, rows))
    print("PASS nested global projection cleanup for literals and factory results")


if __name__ == "__main__":
    main()
