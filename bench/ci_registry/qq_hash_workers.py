def suites(c):
    return [("test_qq_hash_workers", (*c.sh, "--run-linux"))]
