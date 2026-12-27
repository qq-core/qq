"""Checked callable contract cache regression."""


def suites(c):
    return [("test_mod_cache_callable", c.sh)]
