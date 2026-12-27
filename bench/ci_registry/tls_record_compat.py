def suites(c):
    return [("test_tls_record_compat", [*c.sh, "--target", "x86_64-linux"])]
