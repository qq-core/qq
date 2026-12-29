def suites(c):
    return [
        ("test_scfg_e132_fields", ("--selfhost", c.qq)),
        ("test_scfg_retained_input_alias", c.pair),
    ]
