def suites(c):
    return [("test_coverage_c11_split", (*c.sh, "--std", "std"))]
