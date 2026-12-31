from . import Variant


def suites(c):
    script = "test_scfg_stdlib_cutover"

    def job(*args):
        return Variant(script, (*c.pair, *args), lambda: None)

    groups = 4
    return [
        (script, (*c.pair, "--callers-only")),
        ("test_scfg_apps_cutover", c.pair),
        ("test_scfg_cutover_imports", job("--imports-only", "compiler")),
        ("test_scfg_cutover_mir", job("--imports-only", "mir")),
        *((f"{script}_{i}", job("--sdk-part", str(i), str(groups))) for i in range(1, groups + 1)),
    ]
