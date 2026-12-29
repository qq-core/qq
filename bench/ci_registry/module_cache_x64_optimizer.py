"""Compare cached and fresh x86-64 optimizer output."""


def suites(c):
    return [("test_mod_cache_x64_optimizer", c.sh)]
