#!/usr/bin/env python3
"""Check interface edits behind two selective re-exports."""
from argparse import ArgumentParser
from pathlib import Path
from tempfile import TemporaryDirectory

from test_mod_cache_check import ROOT, Trial, change, require_running_image

MEMBERS = "Pair,Mode,K,id,bias"
PROVIDER = "struct Pair: a,b uint\nenum Mode: off on\nconst K=5\nid<T>(x T) T: x\nbias() uint: 3\n"
ENTRY = """import facade
main() uint:
 p=facade.Pair{a=11 b=12}
 p.a+facade.Pair.size+(facade.Mode.on as uint)+facade.K+(facade.id<uint>(3) as uint)+facade.bias()
"""


def same_stamp(path, source):
    before = path.stat()
    change(path, source)
    after = path.stat()
    if (after.st_size, after.st_mtime_ns) != (before.st_size, before.st_mtime_ns):
        raise RuntimeError(f"fixture edit changed the file size or mtime: {path.name}")


def records(trial):
    return tuple(trial.records(kind) for kind in ("graph", "qmi"))


def exercise(trial):
    change(trial.side, f"pub import core: {MEMBERS}\n")
    change(trial.root / "facade.qq", f"pub import side: {MEMBERS}\n")
    change(trial.main, ENTRY)
    change(trial.core, PROVIDER)
    trial.compare()
    initial = records(trial)
    assert tuple(map(len, initial)) == (1, 4), initial

    revised = PROVIDER.replace("bias() uint: 3", "bias() uint: 4")
    same_stamp(trial.core, revised)
    trial.compare()
    assert records(trial) == initial, "an unchanged interface caused record writes"
    same_stamp(trial.core, PROVIDER)
    trial.compare()
    assert records(trial) == initial

    source = PROVIDER
    for old, new in (("a,b uint", "b,a uint"), ("off on", "on off"), ("K=5", "K=8")):
        source = source.replace(old, new)
        same_stamp(trial.core, source)
        before = records(trial)
        trial.compare()
        after = records(trial)
        assert before[0] != after[0] and before[1] != after[1], new
        assert tuple(rows.keys() for rows in after) == tuple(rows.keys() for rows in initial), new

    same_stamp(trial.main, ENTRY.replace("id<uint>", "id<byte>"))
    before = records(trial)
    trial.compare()
    current = records(trial)
    assert current[0] != before[0] and current[1] != before[1], "generic instantiation reused old records"

    same_stamp(trial.core, source.replace("b,a uint", "b,z uint"))
    failed = trial.compare(1)
    assert b"E115" in failed[1] + failed[2], failed
    assert records(trial) == current, "a failed edit replaced successful records"
    same_stamp(trial.core, source)
    trial.compare()
    assert records(trial) == current, "reverting a failed edit did not reuse the records"


def main():
    if not __debug__:
        raise SystemExit("this regression requires Python assertions")
    parser = ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    if not require_running_image():
        return
    with TemporaryDirectory(prefix="qq_check_reexports_") as path:
        exercise(Trial(Path(path).resolve(), args.qq.resolve()))
    print("PASS same-stamp transitive checked interfaces", flush=True)


if __name__ == "__main__":
    main()
