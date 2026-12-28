def suites(c):
    return [("test_qqlite_checkpoint", (*c.sh, "--verify-output"))]
