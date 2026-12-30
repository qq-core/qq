def suites(c):
    return [("test_win_child_proc", [*c.sh, "--allow-build-only"]),
            ("test_win_c11_process", [*c.pair, "--allow-missing"])]
