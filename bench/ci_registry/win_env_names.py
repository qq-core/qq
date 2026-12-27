def suites(c):
    return [("test_win_env_names", [*c.sh, "--allow-build-only"])]
