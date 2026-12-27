def suites(c):
    return [("test_hash_windows", [*c.sh, "--allow-no-wine"])]
