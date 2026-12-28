#!/usr/bin/env python3
"""Run each qq listing in The qq Book and check its quoted diagnostics."""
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


def fences(page: Path):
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
        yield where, info, "\n".join(body) + "\n"


def listings(page: Path, *, excerpts: dict[str, str] | None = None,
             doc_tests: set[str] | None = None):
    blocks = list(fences(page))
    for i, (where, info, source) in enumerate(blocks):
        if not re.match(r"qq(?:\s|$)", info):
            continue
        match = MODE.fullmatch(info)
        if not match:
            raise ValueError(f"{where}: invalid listing mode {info!r}")
        if not source.strip():
            raise ValueError(f"{where}: empty {info} listing")
        # Captions and instructions can separate the source from its next block.
        if i + 1 < len(blocks):
            _, kind, text = blocks[i + 1]
            if match[2] and kind == "text" and excerpts is not None:
                excerpts[where] = text
            elif not match[2] and kind == "sh" and doc_tests is not None:
                # Read the command as an expectation. Never execute the shell block.
                if any(line.partition("#")[0].split() == ["qq", "test", "--doc", "main.qq"]
                       for line in text.splitlines()):
                    doc_tests.add(where)
        yield where, match[1].split()[0].rstrip(":"), match[2], source


def invoke(cmd: list[str], directory: Path, status: int):
    rc, out, err, expired = run_cmd(cmd, 20, directory, compiler_env())
    label = "qq " + " ".join(cmd[1:])
    if expired:
        raise ValueError(f"{label} timed out")
    if rc != status:
        raise ValueError(f"{label} exited {rc}\n{out}{err}")
    return out, err


def check_excerpt(qq: str, directory: Path, excerpt: str):
    # Chapters can use a different filename. Keep all source in main.qq.
    name = excerpt.partition(":")[0]
    if not re.fullmatch(r"[\w-]+\.qq", name):
        raise ValueError(f"invalid diagnostic excerpt\n{excerpt}")
    out, err = invoke([qq, "check", "main.qq"], directory, 1)
    actual = re.sub(r"^main\.qq:", name + ":", out + err, flags=re.M)
    # Some excerpts stop before a suggested fix. Compare every quoted line in full.
    lines = excerpt.splitlines()
    if actual.splitlines()[:len(lines)] != lines:
        raise ValueError(f"book quotes\n{excerpt}qq check printed\n{actual}")


def verify(qq: str, directory: Path, mode: str, expected: str | None, source: str,
           *, require_doc: bool = False):
    (directory / "main.qq").write_text(source, encoding="utf-8")
    cmd = [qq, "check" if expected else mode]
    # Avoid a separate C compilation per listing on the Linux CI host.
    if mode in ("run", "test") and direct_runner(CI_TARGET, ROOT) == ():
        cmd.extend(("-t", CI_TARGET))
    if mode != "run":
        cmd.append("--json")
    cmd.append("main.qq")
    check_result(cmd, directory, expected)
    # Let qq distinguish real fences from quoted examples and raw strings.
    # A printed --doc command must still select tests if the marker changes.
    if require_doc or (not expected and "///" in source and "qq test" in source):
        check_result([qq, "test", "--doc", "--json", "main.qq"], directory, None,
                     allow_empty=not require_doc)


def check_result(cmd: list[str], directory: Path, expected: str | None, *, allow_empty: bool = False):
    mode = cmd[1]
    out, err = invoke(cmd, directory, 1 if expected else 0)
    if mode == "run":
        return
    try:
        report = json.loads(out)
    except ValueError as exc:
        raise ValueError(f"invalid qq {mode} output\n{out}{err}") from exc
    if not isinstance(report, dict):
        raise ValueError(f"expected a JSON object, got {out}")
    if mode == "test":
        total = report.get("total")
        if (type(total) is not int or total < 0 or report.get("passed") != total
                or report.get("failed") != 0 or report.get("skipped")):
            raise ValueError(f"expected all tests to pass\n{out}{err}")
        if not total and not allow_empty:
            raise ValueError(f"expected at least one test from qq {' '.join(cmd[1:])}\n{out}{err}")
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
    excerpts = {}
    doc_tests = set()
    # A new chapter must pass even before it appears in the table of contents.
    for page in sorted(BOOK.rglob("*.md")):
        for where, mode, expected, source in listings(page, excerpts=excerpts, doc_tests=doc_tests):
            with tempfile.TemporaryDirectory(prefix="qq-book-") as tmp:
                directory = Path(tmp)
                try:
                    verify(qq, directory, mode, expected, source, require_doc=where in doc_tests)
                    if where in excerpts:
                        check_excerpt(qq, directory, excerpts[where])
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
