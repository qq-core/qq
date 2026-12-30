def suites(c):
    return [
        ("test_volatile_checks", c.pair),
        ("test_rv32_mmio_widths", c.sh),
    ]
