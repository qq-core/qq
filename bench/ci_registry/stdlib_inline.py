def suites(c):
    return [
        ("test_stdlib_inline", c.both),
        ("test_verify_stdlib", c.sh),
        ("test_verify_stdlib_inventory", []),
    ]
