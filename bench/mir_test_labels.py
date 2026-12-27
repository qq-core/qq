"""Recognize qq test names in well-formed source without evaluating interpolations."""
import codecs
import re

TOKEN = re.compile(
    rb"""(?:#|//).*|'(?:\\.|[^'\\\r\n])*'|\bf"|"""
    rb'(?:(\btest\b)[ \t\r]*)?(?:\br"([^"]*)"|"((?:\\.|[^"\\\r\n])*)")'
)
TEXT = re.compile(rb'\\.|\{\{|[{"]', re.S)
EXPR = re.compile(rb'''\\"(?:\\[^"]|[^\\])*\\"|"(?:\\.|[^"\\])*"|'(?:\\.|[^'\\])*'|[{}]''', re.S)
ESC = re.compile(rb'\\(?:x[\da-fA-F]{2}|.)')


def after_format(data, pos):
    depth = 0
    while token := (EXPR if depth else TEXT).search(data, pos):
        pos = token.end()
        if not depth and token[0] == b'"':
            return pos
        depth += (token[0] == b"{") - (token[0] == b"}")
    raise ValueError("Unclosed formatted string")


def names(data):
    pos = 0
    while token := TOKEN.search(data, pos):
        pos = token.end()
        if token[0] == b'f"':
            pos = after_format(data, pos)
        elif token[1]:
            raw, text = token[2], token[3]
            if raw is None:
                # A digit following \0 is a separate byte.
                raw = ESC.sub(lambda m: codecs.escape_decode(m[0])[0], text)
            yield raw.decode(errors="replace")
