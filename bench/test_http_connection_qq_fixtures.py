#!/usr/bin/env python3
from test_stdlib_inline import run_fixture

CASES = {
    "tests/qq/http_connection_token_grammar.qq": (
        "outbound Connection options reject malformed token lists before dialing",
    ),
}

RUNS = (
    ("Stage 0 native", "qqc", "native", False),
    ("Selfhost native", "qq", "native", False),
    ("Selfhost x86_64-linux", "qq", "x86_64-linux", False),
)

if __name__ == "__main__":
    raise SystemExit(run_fixture("http_connection", CASES, RUNS))
