#!/usr/bin/env python3
"""Verify and run the standard library HTTP/2 drivers on Linux."""
import argparse
from pathlib import Path
import sys

from ci_regressions import expected_test_cases
from direct_linux import TARGETS
from test_stdlib_inline import ROOT, check, linux_runnable

REQUIRED = {
    "std/_h2_recv.qq": (
        "H2 Reader retains a fragmented frame across would-block and handoff",
        "H2 Reader leaves a buffered frame untouched at its deadline",
        "H2 Reader reports EOF after a partial frame",
        "H2 Reader exact reads preserve progress when the peer closes",
        "H2 Reader grows a large payload only with bytes received",
        "H2 Reader keeps received bytes on a short large frame",
        "H2 Reader waits for a staged payload under the original deadline",
        "H2 Reader releases idle storage and preserves a partial payload",
        "H2 Reader keeps a large frame separate from recycled storage",
        "H2 Reader reuses capacity across different small frame sizes",
    ),
    "std/_h2_test.qq": (
        "h2 fingerprint, pseudo/header ordering, and loopback h2c",
        "h2 header validation and request encoding",
        "h2 RFC 9113 adversarial framing, window overflow, and continuation flood",
        "h2 header cap alignment and response WINDOW_UPDATE",
    ),
    "tests/qq/h2_idle_control.qq": (
        "HTTP/2 applies an idle SETTINGS pause before opening the next stream",
        "HTTP/2 applies a buffered idle GOAWAY without opening another stream",
        "HTTP/2 honors a buffered initial SETTINGS pause",
        "HTTP/2 can open the first stream before partial SETTINGS finishes",
        "HTTP/2 applies the initial header limit without consuming stream one",
    ),
    "tests/qq/h2_priority_settings.qq": (
        "H2 stops sending legacy priority after the peer opts out",
        "H2 retains legacy priority when the peer leaves it enabled",
    ),
    "tests/qq/h2_transport_eof.qq": (
        "H2 retires an active connection on EOF between frames",
        "H2 retires an active connection on EOF inside a frame",
        "H2 reports a peer close as a transport failure before opening a stream",
        "H2 closes a truncated idle frame without allocating a stream ID",
    ),
}


def inventory():
    sources = tuple(REQUIRED)
    cases = expected_test_cases(sources)
    missing = [(path, name) for path, names in REQUIRED.items() for name in names if (path, name) not in cases]
    if missing:
        raise ValueError(f"missing required HTTP/2 cases {missing}")
    repeated = [case for case, count in cases.items() if count != 1]
    if repeated:
        raise ValueError(f"duplicate HTTP/2 cases {repeated}")
    return sources, cases


def verify(qq):
    sources, cases = inventory()
    for target in TARGETS:
        if not linux_runnable(target):
            raise ValueError(f"missing native host or emulator for {target}")
        for release in (False, True):
            count = check(qq, target, False, sources, cases, verify=True, release=release)
            profile = "release" if release else "dev"
            print(f"PASS {target} {profile} {count} HTTP/2 cases across {len(sources)} verified drivers", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin" / "qq")
    verify(parser.parse_args().qq)


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as error:
        sys.exit(f"FAIL {error}")
