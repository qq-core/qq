def suites(c):
    return [("test_rv32_stack_budget", (*c.sh, "--require-qemu"))]
