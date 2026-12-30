#!/usr/bin/env python3
"""Check that coverage records the software bodies of measured SDK intrinsics."""

import argparse
from pathlib import Path
import tempfile

from test_cli_coverage import coverage_report, run

SOURCE = """\
import std/math

test "square roots":
 assert(math.sqrt(81)==9)
 assert(math.sqrt_f32(144)==12)
 assert(math.f64_bits(math.sqrt(-0.0))==0x8000000000000000)
 assert(math.is_nan(math.sqrt(-1)))
"""

RENAMED_MATH = """\
@intrinsic(f64_sqrt) root(x f64) f64: if x==81: 9 else: x
@intrinsic(f32_sqrt) root32(x f32) f32: if x==144: 12 else: x
sqrt(x f64) f64: x+1
sqrt_f32(x f32) f32: x+2
"""

RENAMED = """\
import std/math

test "square roots":
 assert(math.root(81)==9)
 assert(math.root32(144)==12)
 assert(math.sqrt(81)==82)
 assert(math.sqrt_f32(144)==146)
"""


def measure(qq, root, sdk, body, names):
    source = root / 'square_roots.qq'
    source.write_text(body, encoding='utf-8')
    math = sdk / 'math.qq'
    lcov = root / 'math.info'
    result = run(qq, root, sdk, '--coverage', '--release', '--lcov', lcov,
                 '-t', 'native', '-k', 'square roots', math, source=source.name)
    coverage_report(result, selected=1)
    records = lcov.read_text(encoding='utf-8').splitlines()
    sources = [Path(row[3:]).resolve() for row in records if row.startswith('SF:')]
    if sources != [math.resolve()]:
        raise AssertionError(sources)
    calls = {name: int(n) for n, name in (row[5:].split(',', 1) for row in records if row.startswith('FNDA:'))}
    roots = {name: calls.get(name, 0) for name in names}
    if not all(roots.values()):
        raise AssertionError(roots)


def check(args, root):
    measure(args.qq, root, args.std, SOURCE, ('sqrt', 'sqrt_f32'))
    renamed = root / 'sdk'
    renamed.mkdir()
    (renamed / 'math.qq').write_text(RENAMED_MATH, encoding='utf-8')
    measure(args.qq, root, renamed, RENAMED, ('root', 'root32', 'sqrt', 'sqrt_f32'))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda arg: Path(arg).resolve(), required=True)
    with tempfile.TemporaryDirectory(prefix='qq-coverage-sdk-') as directory:
        check(parser.parse_args(), Path(directory))
    print('SDK square root coverage passed')


if __name__ == '__main__':
    main()
