#!/usr/bin/env python3
"""Generate the selfhost emitter from the C11 signal runtime."""

import argparse
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
RUNTIMES = (
    ("src/backend/c11/signal_runtime.c", "selfhost/src/cgen_signal_runtime.qq"),
    ("src/backend/c11/signal_accept.c", "selfhost/src/cgen_signal_accept.qq"),
)


def render(source: str, relative_path: str) -> str:
    lines = [
        f"/// Generated from {relative_path} by scripts/gen_c11_signal.py.\n",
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
    for relative_path, target_path in RUNTIMES:
        source = (ROOT / relative_path).read_text(encoding="utf-8")
        output = ROOT / target_path
        expected = render(source, relative_path).encode("utf-8")
        if args.check:
            if not output.is_file() or output.read_bytes() != expected:
                raise SystemExit(f"Run python3 scripts/gen_c11_signal.py to update {target_path}.")
        else:
            output.write_bytes(expected)


if __name__ == "__main__":
    main()
