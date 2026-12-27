#!/usr/bin/env python3
"""Run each qq fence in The qq Book as an independent source file."""
from __future__ import annotations

import argparse
from collections import Counter
import json
from pathlib import Path
import re
import sys
import tempfile

from direct_host import direct_runner
from torture_output import compiler_env, run_cmd

ROOT = Path(__file__).resolve().parents[1]
BOOK = ROOT / "docs/book"
CI_TARGET = "x86_64-linux"
FENCE = re.compile(r"([ >\t]*(?:(?:[-+*]|[0-9]+[.)])[ \t]+)?)(`{3,}|~{3,})(.*)")
MODE = re.compile(r"qq\s+(run(?:\s+playground)?|test|check|expect-error:\s+(E[0-9]{3}))")


def listings(page: Path):
    # Consume other fences too. An example of Markdown can itself contain a qq fence.
    lines = enumerate(page.read_text(encoding="utf-8").split("\n"), 1)
    for number, line in lines:
        if line.lstrip().startswith("<!--"):
            while "-->" not in line:
                if (row := next(lines, None)) is None:
                    raise ValueError(f"{page}:{number}: unclosed comment")
                _, line = row
            continue
        opening = FENCE.fullmatch(line)
        if not opening:
            continue
        indent, marker, info = opening.groups()
        if marker[0] == "`" and "`" in info:
            continue  # Inline code at the start of a paragraph.
        # Continuation lines replace a Markdown list marker with spaces.
        indent = re.sub(r"[^> \t]", " ", indent)
        info = info.strip()
        where = f"{page.relative_to(ROOT)}:{number}"
        closing = re.compile(r"[ >\t]*" + marker + marker[0] + r"*[ \t]*")
        body = []
        for _, line in lines:
            if closing.fullmatch(line):
                break
            body.append(line.removeprefix(indent))
        else:
            raise ValueError(f"{where}: unclosed fence")
        if not re.match(r"qq(?:\s|$)", info):
            continue
        match = MODE.fullmatch(info)
        if not match:
            raise ValueError(f"{where}: invalid listing mode {info!r}")
        source = "\n".join(body) + "\n"
        if not source.strip():
            raise ValueError(f"{where}: empty {info} listing")
        yield where, match[1].split()[0].rstrip(":"), match[2], source


def verify(qq: str, directory: Path, mode: str, expected: str | None, source: str):
    (directory / "main.qq").write_text(source, encoding="utf-8")
    cmd = [qq, "check" if expected else mode]
    # Avoid a separate C compilation per listing on the Linux CI host.
    if mode in ("run", "test") and direct_runner(CI_TARGET, ROOT) == ():
        cmd.extend(("-t", CI_TARGET))
    if mode != "run":
        cmd.append("--json")
    cmd.append("main.qq")
    rc, out, err, expired = run_cmd(cmd, 20, directory, compiler_env())
    if expired:
        raise ValueError(f"qq {cmd[1]} timed out")
    if rc != (1 if expected else 0):
        raise ValueError(f"qq {cmd[1]} exited {rc}\n{out}{err}")
    if mode == "run":
        return
    try:
        report = json.loads(out)
    except ValueError as exc:
        raise ValueError(f"invalid qq {cmd[1]} output\n{out}{err}") from exc
    if not isinstance(report, dict):
        raise ValueError(f"expected a JSON object, got {out}")
    if mode == "test":
        total = report.get("total")
        if not total or report.get("passed") != total or report.get("failed") != 0 or report.get("skipped"):
            raise ValueError(f"expected at least one test and all passing\n{out}{err}")
    elif expected:
        errors = report.get("errors")
        if (report.get("ok") is not False or not isinstance(errors, list) or not errors
                or any(not isinstance(e, dict) or e.get("code") != expected for e in errors)):
            raise ValueError(f"expected only {expected}\n{out}{err}")
    elif report.get("ok") is not True or report.get("errors"):
        raise ValueError(f"expected a clean check\n{out}{err}")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    args = parser.parse_args()
    qq = str(args.qq.resolve())
    counts = Counter()
    # A new chapter must pass even before it appears in the table of contents.
    for page in sorted(BOOK.rglob("*.md")):
        for where, mode, expected, source in listings(page):
            with tempfile.TemporaryDirectory(prefix="qq-book-") as tmp:
                try:
                    verify(qq, Path(tmp), mode, expected, source)
                except ValueError as exc:
                    label = f"{mode}: {expected}" if expected else mode
                    raise ValueError(f"{where}: qq {label} failed: {exc}") from exc
            counts[mode] += 1
    if not counts:
        raise ValueError("no qq listings in docs/book")
    detail = ", ".join(f"{count} {mode}" for mode, count in sorted(counts.items()))
    print(f"PASS {sum(counts.values())} book listings ({detail})")


if __name__ == "__main__":
    try:
        main()
    except (OSError, ValueError) as exc:
        sys.exit(str(exc))
