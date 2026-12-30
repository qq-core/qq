def suites(c):
    return [(name, (*c.sh, "--std", "std")) for name in ("test_coverage", "test_cli_coverage", "test_coverage_sdk")]
