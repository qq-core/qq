"""Register the paired lexer recovery test."""


def suites(c):
    return [("test_lex_escape_recovery", c.both)]
