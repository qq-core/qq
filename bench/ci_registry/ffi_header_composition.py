def suites(c):
    return [
        ("test_ffi_header_composition", [*c.sh, "--require-compilers"]),
        ("test_ffi_header_module_names", c.sh),
    ]
