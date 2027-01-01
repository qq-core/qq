# SPDX-License-Identifier: Apache-2.0
"""Compiler selection for SCFG fixtures with standalone expectations."""
from __future__ import annotations

from argparse import ArgumentParser, Namespace
from collections.abc import Sequence
from pathlib import Path


def parse_compilers(
    parser: ArgumentParser, *, defaults: tuple[Path, Path] | None = None,
    namespace: Namespace | None = None,
) -> tuple[tuple[Path, ...], str]:
    parser.add_argument("--stage0", type=Path, help="Stage 0 compiler for paired checks")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--selfhost", type=Path, help="Selfhost compiler for paired checks")
    mode.add_argument("--qq", type=Path, help="run checks only on this Selfhost compiler")
    args = parser.parse_args(namespace=namespace)

    def resolve(path: Path) -> Path:
        path = path.resolve()
        if not path.is_file():
            parser.error(f"compiler binary not found: {path}")
        return path

    if args.qq is not None:
        if args.stage0 is not None:
            parser.error("--stage0 cannot be combined with --qq")
        return (resolve(args.qq),), "Selfhost-only"
    stage0, selfhost = args.stage0, args.selfhost
    if defaults is not None:
        stage0, selfhost = stage0 or defaults[0], selfhost or defaults[1]
    if stage0 is None or selfhost is None:
        parser.error("provide --stage0 and --selfhost together, or use --qq")
    stage0, selfhost = resolve(stage0), resolve(selfhost)
    if stage0.samefile(selfhost):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    return (stage0, selfhost), "paired"


def matching_results(results: Sequence[object]) -> bool:
    return bool(results) and all(result == results[0] for result in results[1:])
