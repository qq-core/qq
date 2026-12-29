def suites(c):
    return [(name, c.both) for name in (
        "test_parser_hints",
        "test_for_header_recovery",
        "test_multiline_logic",
    )]
