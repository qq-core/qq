"""Checked module replay for release builds that emit C11."""


def suites(c):
    return [("test_mod_cache_c11_check", c.sh)]
