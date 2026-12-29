from test_shared_mir import PILOT, ROOT, case_names

from . import Variant


def _variants(c, folder, pattern, prefix, required, options=()):
    # Keep each file within the command timeout. Helper modules have no tests of their own.
    jobs = []
    for path in sorted((ROOT / folder).glob(pattern)):
        file = path.relative_to(ROOT).as_posix()
        if not case_names(file):
            continue
        name = path.stem.removesuffix("_test")
        required.discard(name)
        label = "mir_typed_abi" if name == "mir_abi" and folder == PILOT else name
        args = (*c.both, *options, "--tests-only", file)
        jobs.append((prefix + label, Variant("test_shared_mir", args, lambda: None)))
    if required:
        raise ValueError(f"missing MIR test suites in {folder}: {sorted(required)}")
    return jobs


def suites(c):
    verified = ("--verify-output",)
    emitter_suites = {"mirv2_bridge", "mirv2_c11", "mirv2_c11_invoke"}
    return [
        ("test_shared_mir", c.both),
        *_variants(c, PILOT, "mir_*_test.qq", "test_shared_", {"mir_entry", "mir_abi", "mir_coalesce"}),
        *_variants(c, "selfhost/mir2", "*_test.qq", "test_shared_mir2_", {"verify"}, verified),
        *_variants(c, "selfhost/src", "mirv2_*_test.qq", "test_shared_", emitter_suites, verified),
    ]
