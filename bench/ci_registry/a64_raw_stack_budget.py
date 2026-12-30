def suites(c):
    return [("test_a64_raw_stack_budget", (*c.sh, "--require-emu"))]
