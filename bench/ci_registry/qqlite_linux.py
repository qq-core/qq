def suites(c):
    return [("test_qqlite_linux", (*c.sh, "--verify-output"))]
