def suites(c):
    return [("test_win_realpath_dbcs", [*c.both, "--allow-no-wine"])]
