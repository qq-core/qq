def suites(c):
    return [("test_win_c11_positioned_io", [*c.pair, "--allow-missing"])]
