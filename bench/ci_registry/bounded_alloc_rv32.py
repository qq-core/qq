def suites(c):
    return [("test_bounded_alloc_rv32", [*c.sh, "--require-qemu"])]
