from . import Variant


def suites(c):
    variants = (("entry", "mir_entry_test.qq"),)
    return [("test_shared_mir", c.both)] + [
        (f"test_shared_mir_{name}",
         Variant("test_shared_mir", (*c.both, "--tests-only", f"selfhost/mir/{file}"), lambda: None))
        for name, file in variants
    ]
