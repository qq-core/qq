def suites(c):
    return [("test_mir_x64_terminal_args", [*c.sh, "--require-execution"])]
