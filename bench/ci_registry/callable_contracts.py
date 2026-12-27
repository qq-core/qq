"""Check callable type contracts and execution limits on both compilers."""


def suites(c):
    return [("test_callable_contracts", c.both)]
