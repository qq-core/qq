def suites(c):
    return [("test_arena_alignment", (*c.sh, "--require-qemu"))]
