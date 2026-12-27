def suites(c):
    return [("test_win_c11_file_pos", [*c.pair, "--allow-missing"])]
