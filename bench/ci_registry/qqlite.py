def suites(c):
    return [("test_qqlite_pages", (*c.sh, "--verify-output"))]
