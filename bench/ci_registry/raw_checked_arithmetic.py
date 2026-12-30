def suites(c):
    return [("test_raw_checked_arithmetic", (*c.sh, "--require-qemu"))]
