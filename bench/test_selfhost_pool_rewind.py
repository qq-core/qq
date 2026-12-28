#!/usr/bin/env python3
"""Check compiler Pool checkpoints on both compiler generations."""

if __package__:
    from .test_queued_qq_fixtures import run_fixture
else:
    from test_queued_qq_fixtures import run_fixture


def main() -> int:
    cases = {"selfhost/src/pool_test.qq": (
        "pool rewind restores the bump chunk after adopting a buffer",
        "pool rewind preserves the absence of a bump chunk",
    )}
    runs = (
        ("Stage 0 C11", "qqc", "c11", False),
        ("Selfhost native", "qq", "native", False),
        ("Selfhost strict interpreter", "qq", "interp", True),
        ("Selfhost x86-64", "qq", "x86_64-linux", False),
    )
    return run_fixture("compiler Pool", cases, runs)


if __name__ == "__main__":
    raise SystemExit(main())
