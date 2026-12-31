"""Module cache checks, builds and replay."""


def suites(c):
    checks = (
        "test_mod_cache_check",
        "test_mod_cache_reexports",
        "test_mod_cache_audit",
        "test_mod_cache_build",
        "test_mod_cache_build_xdg",
        "test_mod_cache_reach",
        "test_mod_cache_build_elf",
        "test_mod_cache_c11_check",
        "test_mod_cache_c_driver_stats",
        "test_mod_cache_c_generated",
        "test_mod_cache_callable",
        "test_mod_cache_resolution",
        "test_mod_cache_scalar",
        "test_mod_cache_x64",
        "test_mod_cache_x64_image",
        "test_mod_cache_x64_optimizer",
    )
    return [("test_mod_cache_reset", c.both), *((name, c.sh) for name in checks)]
