def suites(c):
    return [
        ("test_mixed_catch_diagnostic", c.both),
        ("test_catch_payload_binding", c.both),
    ]
