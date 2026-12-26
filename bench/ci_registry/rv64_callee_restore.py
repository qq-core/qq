def suites(c):
    return [("test_rv64_callee_restore", [*c.sh, "--require-emu"])]
