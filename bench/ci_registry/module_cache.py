"""Checked module cache regressions."""


def suites(c):
    checks = ("test_mod_cache_check", "test_mod_cache_reexports", "test_mod_cache_audit")
    return [("test_mod_cache_reset", c.both), *((name, c.sh) for name in checks)]
