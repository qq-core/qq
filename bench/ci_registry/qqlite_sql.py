def suites(c):
    return [("test_qqlite_sql", (*c.sh, "--verify-output"))]
