def suites(c):
    return [("test_qqlite_durability", (*c.sh, "--verify-output"))]
