def suites(c):
    return [
        ("test_qq_profile", []),
        ("test_profile_compare", []),
        ("test_profile_linux", []),
        ("test_cli_profile", c.sh),
    ]
