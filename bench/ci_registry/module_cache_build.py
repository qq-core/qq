"""Checked module replay for direct release builds."""


def suites(c):
    return [("test_mod_cache_build", c.sh)]
