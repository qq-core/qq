def suites(c):
    return [("test_qqlite_corruption", (*c.sh, "--verify-output"))]
