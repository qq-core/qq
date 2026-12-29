def suites(c):
    return [("test_process_capture_rv64_timeout", [*c.sh, "--allow-missing"])]
