def suites(c):
    return [("test_win_extended_staging", [*c.sh, "--allow-no-wine"])]
