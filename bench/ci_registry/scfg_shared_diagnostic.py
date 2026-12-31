def suites(c):
    return [("test_scfg_shared_diagnostic", [*c.sh, "--stage0", c.qqc])]
