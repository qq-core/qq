"""Import and package context used by the checked module cache."""


def suites(c):
    return [("test_mod_cache_resolution", c.sh)]
