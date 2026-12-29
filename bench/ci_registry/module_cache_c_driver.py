"""Native C compiler driver behavior."""


def suites(c):
    return [("test_mod_cache_c_driver_stats", c.sh), ("test_mod_cache_c_generated", c.sh)]
