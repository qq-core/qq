#!/usr/bin/env python3
"""Generate the selfhost emitter from the C11 signal runtime."""

import argparse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE = ROOT / "src/backend/c11/signal_runtime.c"
OUTPUT = ROOT / "selfhost/src/cgen_signal_runtime.qq"


def render(source: str) -> str:
    lines = [
        "/// Generated from src/backend/c11/signal_runtime.c by scripts/gen_c11_signal.py.\n",
        "import cgen.*\n\n",
        "pkg emit(g *CGen) uses alloc mem:\n",
    ]
    for i, fragment in enumerate(source.split('"')):
        if i:
            lines.append(r' cgen.w(g,"\"")' + "\n")
        if fragment:
            lines.append(f' cgen.w(g,r"{fragment}")\n')
    return "".join(lines)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true")
    args = parser.parse_args()
    expected = render(SOURCE.read_text(encoding="utf-8")).encode("utf-8")
    if args.check:
        if not OUTPUT.is_file() or OUTPUT.read_bytes() != expected:
            raise SystemExit("Run python3 scripts/gen_c11_signal.py to update the selfhost signal emitter.")
    else:
        OUTPUT.write_bytes(expected)


if __name__ == "__main__":
    main()
