"""Check cross-module readonly field access with both compilers."""


def suites(c):
    return [("test_readonly_fields", c.both)]
