#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check initialization, read-only storage and frame accounting in function contracts."""
import argparse
import json
from pathlib import Path
import re
import subprocess
import tempfile

from scfg_test_args import parse_compilers

CI_SUITE = "pair"

HEADER = """struct Entry: data *uint
struct Bundle: item Entry
valid(item Entry) bool: true
"""


def declarations(params, test, effects=""):
    signature = f"({params}) bool{effects} req {test} ens ret && {test}"
    return f"prepare{signature} {{ true }}\nextern accept{signature}\n"


def cases():
    missing = declarations("x *uint", "valid(Entry{})")
    yield "required field", HEADER + missing, "E133", "Entry{}"
    local = "if flag { item Entry; true } else { true }"
    yield "extern only", f"struct Entry: data *uint\nextern accept(flag bool) bool req {local} ens {local}\n", "E133", "item Entry;"
    binding = "if flag { local=x.item; true } else { true }"
    readonly = declarations("x const *Bundle,flag bool", binding)
    yield "read-only field", HEADER + readonly, "E114", "x.item"
    empty = "enum Empty {}\nstruct Choice: item Empty\nok(x Choice) bool: true\n"
    yield "empty enum", empty + declarations("x uint", "ok(Choice{})", " uses mem"), "E133", "Choice{}"
    yield "explicit field", HEADER + declarations("x *uint", "valid(Entry{x})"), None, None
    yield "mutable field", HEADER + declarations("x *Bundle,flag bool", binding), None, None
    yield "read-only use", HEADER + declarations("x const *Bundle", "valid(x.item)"), None, None
    # The second pass counts storage after a literal true loop. Keep both clauses in
    # the frame total without diagnosing their initializers a second time.
    loop = "prepare(flag bool) bool req true req {0} ens true ens {0} {{ while true {{}} }}\n"
    yield "loop diagnostics", HEADER + loop.format("valid(Entry{})"), "E133", "Entry{}"
    large = "if flag { a [600000000]byte; true } else { true }"
    yield "combined frame", loop.format(large), "E117", "prepare"


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    fixtures = list(cases())
    with tempfile.TemporaryDirectory(prefix="contract_validation_") as work:
        path = Path(work) / "main.qq"
        for name, source, code, marker in fixtures:
            path.write_text(source, encoding="utf-8")
            expected = [(code, line, m.start() + 1)
                        for line, text in enumerate(source.splitlines(), 1) if marker
                        for m in re.finditer(re.escape(marker), text)]
            if bool(expected) != bool(code):
                raise AssertionError(f"Missing diagnostic marker in {name}")
            for binary in binaries:
                for flags in ([], ["--safety-cfg-cutover"]):
                    result = subprocess.run(
                        [binary, "check", "--json", "--no-cache", "--library", *flags, path.name],
                        cwd=work, capture_output=True, text=True, timeout=60,
                    )
                    errors = json.loads(result.stdout).get("errors", [])
                    actual = sorted((e["code"], e["line"], e["col"]) for e in errors)
                    if result.returncode != int(bool(expected)) or actual != expected:
                        raise AssertionError((name, binary, flags, expected, actual, result.stderr))
    print(f"Contract validation passed {len(fixtures)} cases in both checker modes ({mode})")


if __name__ == "__main__":
    main()
