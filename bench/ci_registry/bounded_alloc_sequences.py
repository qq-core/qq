def suites(c):
    return [("test_bounded_alloc_sequences", (*c.sh, "--require-qemu"))]
