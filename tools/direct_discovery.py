"""Find expected test cases and standalone program entry points before running them."""
from collections import Counter
import hashlib
import json
from os import walk
from pathlib import Path
import re
import subprocess


def inventory(root, sdk):
    """Fingerprint suites and runner inputs independently of checkout and SDK locations."""
    digest = hashlib.sha256()

    def add(key, path):
        digest.update(key.encode("utf-8") + b"\0")
        digest.update(hashlib.sha256(path.read_bytes()).digest())

    for name, folder, suffixes in (
        ("std", sdk, (".qq",)), ("tests", root / "tests", (".qq",)),
        ("selfhost", root / "selfhost", (".qq",)),
        # Runner modules import shared helpers and test data from across bench.
        ("bench", root / "bench", (".qq", ".py")),
    ):
        for directory, dirs, files in walk(folder):
            dirs.sort()
            parent = Path(directory)
            relative = parent.relative_to(folder).as_posix()
            prefix = f"{name}/" if relative == "." else f"{name}/{relative}/"
            for entry in sorted(files):
                if entry.endswith(suffixes) or entry == "qq.toml":
                    add(prefix + entry, parent / entry)
    for path in sorted((root / "tools").glob("direct_*.py")):
        add(path.relative_to(root).as_posix(), path)
    return digest.hexdigest()


def has_main(compiler, source, child):
    if b"main" not in source.read_bytes():
        return False
    # Ask the parser. A top-level entry may follow a braced declaration on the
    # same line and a method called main must not be treated as a program.
    p = subprocess.run([compiler, "sigs", "--no-deps", "--json", source], env=child,
                       capture_output=True, timeout=30)
    if p.returncode:
        raise ValueError(f"sigs exited {p.returncode}: {p.stderr.decode(errors='replace')}")
    modules = json.loads(p.stdout)["modules"]
    if len(modules) != 1 or not isinstance(modules[0], dict):
        raise ValueError("expected one source module")
    return any(fn["name"] == "main" for fn in modules[0].get("fns", []))


# sigs omits tests. Count their titles independently so a lost result cannot hide
# behind consistent totals. Skip literals and comments, including nested quotes
# inside interpolated expressions.
_TOKEN = re.compile(
    rb'''//[^\n]*|'(?:\\.|[^'\\\n])+'|test[ \t]*"(?P<name>(?:[^"\\\r\n]|\\.)*)"'''
    # A raw title or literal ends at the first quote followed by its opening hash count.
    rb'|(?P<raw_test>test[ \t]+)?r(?P<hashes>#*)"(?P<raw>(?s:.*?))"(?P=hashes)'
    rb'|(?P<fmt>f")|"(?:[^"\\\r\n]|\\.)*"'
    # Identifiers consume their digits, decimals stop before the next keyword.
    rb'|[A-Za-z_]\w*|[0-9][0-9_]*(?:\.[0-9][0-9_]*)?(?:[eE][+-]?[0-9][0-9_]*)?'
)


def _after_format(text, i):
    depth = quote = 0
    while i < len(text):
        c = text[i]
        i += 1
        if c == ord("\\") and (not depth or quote):
            if quote == 1 and text[i:i + 1] == b'"':
                quote = 0
            i += 1
        elif quote:
            # As in the lexer, 1 denotes an escaped delimiter. Only \" closes it.
            if quote != 1 and c == quote:
                quote = 0
        elif not depth:
            if c in b'"\r\n':
                break
            if c == ord("{"):
                if text[i:i + 1] == b"{":
                    i += 1
                else:
                    depth = 1
        elif c in b"\"'":
            quote = c
        elif c == ord("\\") and text[i:i + 1] == b'"':
            quote = 1
            i += 1
        elif c in b"{}":
            depth += 1 if c == ord("{") else -1
    return i


def declared_tests(source):
    # qq strings encode individual bytes. In particular \0 never consumes a following digit.
    escapes = {b"n": b"\n", b"r": b"\r", b"t": b"\t", b"0": b"\0"}

    def unescape(match):
        code = match[1]
        return bytes([int(code[1:], 16)]) if len(code) == 3 else escapes.get(code, code)

    names = Counter()
    text = source.read_bytes()
    start = 0
    while match := _TOKEN.search(text, start):
        start = match.end()
        if match["fmt"]:
            start = _after_format(text, start)
        elif match["name"] is not None or match["raw_test"]:
            title = match["raw"]
            if title is None:
                title = re.sub(rb"\\(x[\da-fA-F]{2}|.)", unescape, match["name"])
            # sigs.push_jstr keeps UTF-8 spans and escapes each invalid byte as \u00xx.
            name = title.decode("utf-8", "surrogateescape")
            names[re.sub("[\udc80-\udcff]", lambda m: chr(ord(m[0]) - 0xdc00), name)] += 1
    return names
