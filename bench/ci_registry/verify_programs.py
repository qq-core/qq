def suites(c):
    return [
        ("test_verify_programs", (*c.sh, "--run-linux")),
        ("test_verify_receipts", []),
    ]
