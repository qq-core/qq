def suites(c):
    execute = (*c.sh, "--require-execution")
    return [
        ("test_mir_abi", execute),
        ("test_mir_wasm", c.sh),
        ("test_mir_bridge", execute),
        ("test_mir_x64_stack_forward", execute),
        ("test_mir_x64_sequence", execute),
        ("test_mir_x64_spills", c.sh),
        ("test_mir_x64_traps", c.sh),
        ("test_mirv2_c11", c.sh),
        ("test_mirv2_c11_arrays", c.sh),
    ]
