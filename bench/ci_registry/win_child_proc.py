def suites(c):
    return [("test_win_child_proc", [*c.sh, "--allow-build-only"])]
