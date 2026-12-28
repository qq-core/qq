"""Checked module cache regressions."""


def suites(c):
    return [(name, c.sh) for name in ("test_mod_cache_check", "test_mod_cache_reexports", "test_mod_cache_audit")]
