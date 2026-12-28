def suites(c):
    return [("test_native_match_cleanup", (*c.sh, "--target", "aarch64-linux"))]
