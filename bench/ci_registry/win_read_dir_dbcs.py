def suites(c):
    return [("test_win_read_dir_dbcs", [*c.both, "--allow-no-wine"])]
