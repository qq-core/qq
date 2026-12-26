"""Check spaced record literals and their ambiguous neighbors on both compilers."""


def suites(c):
    return [("test_spaced_record_literals", c.both)]
