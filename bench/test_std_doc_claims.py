#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare public SDK descriptions with the compiler's safety reports."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess


# Constant-time complexity is a different claim in collection APIs.
PROTOCOL = re.compile(r"aead|crypto|dns|ed25519|h2|hpack|http|net|pq|sha|tls|ws|x25519")
ZERO = re.compile(r"\b(?:zero|no|0|without) (trust(?! (?:anchor|store|root)s?\b)|uses mem)\b")
HERE = r"in this (?:source )?(?:file|module)"
BEFORE = re.compile(rf"\b(?:{HERE},?|this (?:file|module) itself (?:has|uses|contains)) $")
AFTER = re.compile(rf"^ (?:blocks? |declarations? )?{HERE}\b")
WIDER = re.compile(r"\b(?:dependencies|imports|reachable|transitive|transitively|entire program)\b")
TIMING = re.compile(r"\bconstant time\b(?! style\b)")
CAVEAT = re.compile(
    r"\b(?:no constant time guarantees?|(?:not guaranteed to be|not|does not guarantee) constant time)\b"
)


def normalize(text):
    plain = re.sub(r"[`*]|(?<!\w)_+|_+(?!\w)", "", text.lower()).replace("uses_mem", "uses mem")
    return " ".join(re.sub(r"[-‐‑–]", " ", plain).split())


def check(qq, std):
    def run(*args):
        result = subprocess.run(
            [qq, *args], cwd=std.parent, env={**os.environ, "QQ_STD": str(std)},
            text=True, capture_output=True, timeout=60, check=True,
        )
        if result.stderr:
            raise AssertionError(result.stderr)
        return result.stdout

    files = {path.stem: path for path in sorted(std.glob("[a-z]*.qq"))}
    if not {"tls", "aead", "crypto"} <= files.keys():
        raise AssertionError(f"incomplete SDK at {std}")
    # Read what users see. Private notes and examples in test bodies stay out of the check.
    docs = run("doc", "--no-deps", *files.values())
    pages = re.split(r"^# (\w+)$", docs, flags=re.M)
    if pages[1::2] != list(files):
        raise AssertionError(f"unexpected SDK pages {pages[1::2]}")

    errors = []
    for name, page in zip(files, pages[2::2], strict=True):
        sections = re.split(r"^### `.*`$", page, flags=re.M)
        for section in sections:
            if PROTOCOL.match(name) and TIMING.search(CAVEAT.sub("", normalize(section))):
                errors.append(f"std/{name}: describe the operation without promising constant time")
                break

        # A function's effect list applies to that call. Only compare module text to module totals.
        report = None
        for sentence in re.split(r"(?<=[.!?])\s+", normalize(sections[0])):
            for match in ZERO.finditer(sentence):
                claim = match[1]
                if report is None:
                    report = json.loads(run("safety", "--json", files[name]))
                    if report["ok"] is not True:
                        raise AssertionError(f"std/{name}: safety report failed")
                if claim == "trust":
                    local, total = "root_unsafe_blocks", "reachable_trust_count"
                else:
                    # uses_mem covers loaded declarations. It is not a reachability count.
                    local, total = "root_uses_mem", "uses_mem"
                scoped = BEFORE.search(sentence[:match.start()]) or AFTER.match(sentence[match.end():])
                if report[local] != 0 or (report[total] != 0 and (not scoped or WIDER.search(sentence))):
                    errors.append(f"std/{name}: check scope of zero {claim} "
                                  f"({local}={report[local]}, {total}={report[total]})")
    if errors:
        raise AssertionError("\n".join(errors))
    return len(files)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ("qq", "std"):
        parser.add_argument(f"--{flag}", type=Path, required=True)
    args = parser.parse_args()
    count = check(args.qq.resolve(), args.std.resolve())
    print(f"Checked safety and timing descriptions in {count} SDK pages")
