def suites(c):
    return [("test_mir_x64_stack_literals", [*c.sh, "--require-execution"])]
