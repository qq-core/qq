#!/usr/bin/env python3
"""Check that native probes retain distinct checked source locations across test roots."""

import argparse
from pathlib import Path
import tempfile

from test_cli_coverage import coverage_report, kind_counts, run

ERRORS = """\
read(n int) int!low|high|missing:
 n>=0 else low
 if n>10: fail high
 if n==0: fail missing
 n

rethrow(n int) int!low|high|missing: read(n)?

adjust(n int) int:
 rethrow(n) !low|high: -1 !missing: 0

never() int!unused: fail unused

test "low": assert(adjust(-1)==-1)
test "high": assert(adjust(11)==-1)
test "missing": assert(adjust(0)==0)
"""

CHAIN = """\
struct Item: i int, j int
open(i int) Item!bad:
 i!=0 else bad
 Item{i,1}
Item.more() int!bad:
 i!=1 else bad
 i
work(i int) int!bad: open(i)?.more()?
same(x,y Item) bool: x==y
test "first": assert((work(0) !bad: 100)==100)
test "second": assert((work(1) !bad: 101)==101)
test "success": assert(work(2)?==2 && same(Item{1,2}, Item{1,2}))
"""

LAMBDA = """\
choose(i int) int!bad:
 i!=1 else bad
 i
work(i int) int:
 op Fn() int = || choose(i) !bad: 10
 op()
test "good":
 call Fn() int = || work(2)
 assert(call()==2)
test "bad": assert(work(1)==10)
"""


def errors(coverage):
    return [(s['function'], s['line'], s['column'], s['error'], s['outcome'])
            for s in coverage['uncovered'] if s['kind'] == 'error']


def check_errors(check):
    low = check(ERRORS, '-k', 'low')
    assert kind_counts(low, 'function') == (3, 4) and kind_counts(low, 'error') == (3, 10), low
    assert errors(low) == [
        ('read', 3, 16, 'high', 'fail'),
        ('read', 4, 16, 'missing', 'fail'),
        ('rethrow', 7, 45, 'high', 'propagate'),
        ('rethrow', 7, 45, 'missing', 'propagate'),
        ('adjust', 10, 18, 'high', 'catch'),
        ('adjust', 10, 28, 'missing', 'catch'),
        ('never', 12, 26, 'unused', 'fail'),
    ], low
    full = check(ERRORS, '--release', selected=3)
    assert kind_counts(full, 'function') == (3, 4) and kind_counts(full, 'error') == (9, 10), full
    assert errors(full) == [('never', 12, 26, 'unused', 'fail')], full

    for case, col in (('first', 37), ('second', 29)):
        chain = check(CHAIN, '-k', case)
        assert kind_counts(chain, 'error') == (2, 4), chain
        assert [e for e in errors(chain) if e[4] == 'propagate'] == [('work', 8, col, 'bad', 'propagate')], chain
    full = check(CHAIN, selected=3)
    # Aggregate equality appends a compiler helper after inventory collection.
    assert kind_counts(full, 'function') == (4, 4) and not errors(full), full

    good = check(LAMBDA, '-k', 'good')
    assert kind_counts(good, 'function') == (3, 3), good
    assert any(name.startswith('<lambda@') and (line, tag, action) == (5, 'bad', 'catch')
               for name, line, _, tag, action in errors(good)), good


def check_types(check, root):
    (root / 'common.qq').write_text('id<T>(v T) T: v\n', encoding='utf-8')
    (root / 'shared.qq').write_text('struct Token: code uint\n', encoding='utf-8')
    other = root / 'other.qq'
    other.write_text('import common\nstruct Token: value str\ntest "other": assert(common.id(Token{"x"}).value=="x")\n', encoding='utf-8')
    one = check('import common\nstruct Token: code uint\ntest "one": assert(common.id(Token{1}).code==1)\n', 'other.qq', '-k', 'one')
    assert kind_counts(one, 'function') == (1, 2), one
    assert any(s['function'] == 'id<other.Token>' for s in one['uncovered']), one

    # A local type with the same spelling must not rename a shared instantiation.
    imports = 'import common\nimport shared\n'
    body = 'assert(common.id(shared.Token{1}).code==1)\n'
    other.write_text(imports + 'struct Token: value str\ntest "other": ' + body, encoding='utf-8')
    same = check(imports + 'test "one": ' + body, 'other.qq', '-k', 'one')
    assert kind_counts(same, 'function') == (1, 1), same


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda arg: Path(arg).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-coverage-sites-') as directory:
        root = Path(directory)
        source = root / 'example.qq'

        def check(text, *flags, selected=1):
            source.write_text(text, encoding='utf-8')
            result = run(args.qq, root, args.std, '--coverage', *flags, source=source.name)
            return coverage_report(result, selected=selected)

        check_errors(check)
        check_types(check, root)
    print('native coverage locations passed')


if __name__ == '__main__':
    main()
