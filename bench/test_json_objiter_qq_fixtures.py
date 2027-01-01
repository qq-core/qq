#!/usr/bin/env python3
from test_stdlib_inline import run_fixture

CASES = {
    "tests/qq/json.qq": (
        "json adversarial RFC 8259 rejections",
        "json cursor leaves failed advances and mismatched delimiters unconsumed",
        "json shortest finite floats and nonfinite rollback",
        "json ArrIter and ObjIter pull iteration with alloc, live views, and error checks",
        "JSON string parsing and validation agree on every single-byte escape and word tail",
        "json raw strings stop at the first flagged byte in each word",
        "json ObjIter keeps raw keys and validates the next separator at word boundaries",
        "json ObjIter scans compact key delimiters across word boundaries",
        "JSON unsigned member spans preserve numeric grammar and overflow",
        "pull reads nested values once and can retry a mismatched type",
        "pull appends decoded keys and restores the prefix on a missing colon",
        "pull borrows the original value and resumes at its delimiter",
        "pull restores unread numbers and string output on failure",
        "pull cannot complete a malformed member, delimiter or document",
        "pull shares the depth budget across typed and skipped values",
    ),
}

RUNS = (
    ("Stage 0 interp", "qqc", "interp", False),
    ("Stage 0 native", "qqc", "native", False),
    ("Selfhost strict interp", "qq", "interp", True),
    ("Selfhost native", "qq", "native", False),
    ("Selfhost x86_64-linux", "qq", "x86_64-linux", False),
)

if __name__ == "__main__":
    raise SystemExit(run_fixture("json", CASES, RUNS))
