def suites(c):
    return [("test_win_extended_staging", [*c.both, "--allow-no-wine"])]
