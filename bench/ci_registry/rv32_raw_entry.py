def suites(c):
    return [
        ("test_rv32_raw_entry", [*c.sh, "--require-emu"]),
        ("test_rv32_slice_registers", [*c.sh, "--require-emu"]),
    ]
