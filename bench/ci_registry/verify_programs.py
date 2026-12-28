def suites(c):
    return [
        ("test_verify_programs", (*c.sh, "--run-linux")),
        ("test_verify_wasi_profiles", []),
        ("test_verify_receipts", []),
        ("test_verify_rv32_startup", (*c.sh, "--require-emu")),
    ]
