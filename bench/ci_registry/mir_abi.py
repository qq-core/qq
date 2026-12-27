def suites(c):
    return [
        ("test_mir_abi", [*c.sh, "--require-execution"]),
        ("test_mir_wasm", c.sh),
        ("test_mir_bridge", [*c.sh, "--require-execution"]),
        ("test_mir_x64_stack_forward", [*c.sh, "--require-execution"]),
    ]
