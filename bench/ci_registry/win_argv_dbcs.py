def suites(c):
    return [("test_win_argv_dbcs", [*c.sh, "--allow-no-wine"])]
