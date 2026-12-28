def suites(c):
    return [(name, c.sh) for name in (
        "test_direct_dyn_min",
        "test_direct_elf_exit",
        "test_direct_elf_indirect_result",
        "test_direct_a64_callback_erased",
    )]
