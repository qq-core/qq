from test_shared_mir import PILOT, ROOT, case_names

from . import Variant


def suites(c):
    # Keep each file within the command timeout. Helper modules have no tests of their own.
    jobs = [("test_shared_mir", c.both)]
    required = {"entry", "abi", "coalesce"}
    for path in sorted((ROOT / PILOT).glob("mir_*_test.qq")):
        file = path.relative_to(ROOT).as_posix()
        if not case_names(file):
            continue
        name = path.stem.removeprefix("mir_").removesuffix("_test")
        required.discard(name)
        label = "typed_abi" if name == "abi" else name
        args = (*c.both, "--tests-only", file)
        jobs.append((f"test_shared_mir_{label}", Variant("test_shared_mir", args, lambda: None)))
    if required:
        raise ValueError(f"missing MIR test suites: {sorted(required)}")
    return jobs
