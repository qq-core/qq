"""Exact static executable replay for x86-64 Linux release builds."""


def suites(c):
    return [("test_mod_cache_x64_image", c.sh)]
