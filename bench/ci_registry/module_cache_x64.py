"""Linux x86-64 static function cache regression suite."""


def suites(c):
    return [("test_mod_cache_x64", c.sh)]
