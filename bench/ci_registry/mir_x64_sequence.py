def suites(c):
    return [("test_mir_x64_sequence", [*c.sh, "--require-execution"])]
