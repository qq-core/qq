"""Checked module replay for direct release builds."""


def suites(c):
    return [(name, c.sh) for name in ("test_mod_cache_build", "test_mod_cache_build_xdg", "test_mod_cache_reach")]
