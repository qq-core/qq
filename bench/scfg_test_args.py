# SPDX-License-Identifier: Apache-2.0
"""Compiler selection for SCFG fixtures with standalone expectations."""
from argparse import ArgumentParser
from pathlib import Path


def parse_compilers(parser: ArgumentParser) -> tuple[tuple[Path, ...], str]:
    parser.add_argument("--stage0", type=Path, help="Stage 0 compiler for paired checks")
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--selfhost", type=Path, help="Selfhost compiler for paired checks")
    mode.add_argument("--qq", type=Path, help="run checks only on this Selfhost compiler")
    args = parser.parse_args()
    if args.qq is not None:
        if args.stage0 is not None:
            parser.error("--stage0 cannot be combined with --qq")
        return (args.qq.resolve(),), "Selfhost-only"
    if args.stage0 is None or args.selfhost is None:
        parser.error("provide --stage0 and --selfhost together, or use --qq")
    stage0, selfhost = args.stage0.resolve(), args.selfhost.resolve()
    if stage0.samefile(selfhost):
        parser.error("Stage 0 and Selfhost must be distinct executables")
    return (stage0, selfhost), "paired"
