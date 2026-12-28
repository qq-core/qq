#!/usr/bin/env python3
"""Check that native probes retain distinct checked source locations across test roots."""

import argparse
from pathlib import Path
import tempfile

from coverage_lcov_cases import LAZY, check_lcov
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

CONTROL = """\
classify(n int) int:
 match n:
  0 | 1 => if n==0: 3 else: 4
  2 => 5
  _ => 6

choose(n int) int:
 if n==0: 1
 elif n==1: 2
 else: 3

single(n int) int:
 a int=if n>0: 1 else: 0
 if n<0: return -1
 a

test "zero":
 assert(classify(0)==3)
 assert(choose(0)==1)
 assert(single(0)==0)
test "rest":
 assert(classify(1)==4)
 assert(classify(2)==5)
 assert(classify(3)==6)
 assert(choose(1)==2)
 assert(choose(2)==3)
 assert(single(1)==1)
 assert(single(-1)==-1)
"""

LOGIC = """\
tick(n *uint) bool { *n+=1;true }
logic(n *uint,a,b bool) bool:
 (a&&tick(n))||(b&&tick(n))

accept(x ?uint) uint:
 if n=x: n else: 11

forward(x ?uint) ?uint: x?
unwrap(x ?uint) uint: forward(x) ??7

init(x ?uint) uint:
 y=x
 y??=8
 y ??9

test "none":
 n=0
 assert(!logic(&n,false,false))
 assert(n==0)
 assert(accept(none)==11)
 assert(unwrap(none)==7)
 assert(init(none)==8)

test "some":
 n=0
 assert(logic(&n,true,true))
 assert(n==1)
 assert(logic(&n,false,true))
 assert(n==2)
 assert(accept(1)==1)
 assert(unwrap(2)==2)
 assert(init(3)==3)
"""

LOOPS = """\
scan(s str) uint:
 i=0
 while i<s.len&&s[i]!='\\n': i++
 i

range(n uint) uint:
 count=0
 for i..n if i%2==0:
  if i==2: break
  count+=1
 count

each(s str) uint:
 count=0
 for v in s if v!=' ':
  if v=='x': continue
  count+=1
 count

test "early":
 assert(scan("abcdefghijklmnopq")==17)
 assert(range(9)==1)
 assert(each("ax b")==2)
test "rest":
 assert(scan("x\\n")==1)
 assert(range(1)==1)
 assert(each("")==0)
"""

WILDCARD = """\
read(n int) int!low|high|missing:
 n>=0 else low
 if n>10: fail high
 if n==0: fail missing
 n
safe(n int) int:
 read(n) !low: -1 !_:
  99
test "first": assert(safe(-1)==-1)
test "rest": assert(safe(11)==99)
"""

OWNED = """\
owned(flag bool) int uses alloc:
 f OwnedFn() int=move || { if flag: 1 else: 2 }
 f()
test "first": assert(owned(true)==1)
test "second": assert(owned(false)==2)
"""

FIELDS = """\
struct Holder: val ?Item
struct Item: i ?int
work(h ?Holder) ?int: h?.val?.i?
test "first": assert(work(none)==none)
test "second": assert(work(Holder{none})==none)
test "third": assert(work(Holder{Item{none}})==none)
test "fourth": assert((work(Holder{Item{1}}) ?? 0)==1)
"""

REFLECTION = """\
struct Item: a,b uint
reflect() uint:
 count uint=0
 for f in Item.fields:
  _=f.name
  count+=1
 count
test "first": assert(reflect()==2)
"""

GENERIC = """\
pick<T>(a,b T,flag bool) T: if flag: a else: b
struct Box<T>: item T
Box<T>.get() T: item

test "int":
 assert(pick<int>(1,2,true)==1)
 assert(Box<int>{3}.get()==3)
test "str":
 assert(pick<str>("a","b",false)=="b")
 assert(Box<str>{"a"}.get()=="a")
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

    # Both remaining tags share the wildcard token, even across a line break.
    wild = check(WILDCARD, '-k', 'first')
    assert [e for e in errors(wild) if e[0] == 'safe'] == [
        ('safe', 7, 20, 'high', 'catch'), ('safe', 7, 20, 'missing', 'catch'),
    ], wild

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
    common = """\
id<T>(v T) T: v
unused<T>(v T) T: v
struct Shelf<T>: value T
Shelf<T>.get() T: value
"""
    (root / 'common.qq').write_text(common, encoding='utf-8')
    (root / 'shared.qq').write_text('struct Token: code uint\n', encoding='utf-8')
    other = root / 'other.qq'
    other.write_text('import common\nstruct Token: value str\ntest "other": assert(common.id(Token{"x"}).value=="x")\n', encoding='utf-8')
    one = check('import common\nstruct Token: code uint\ntest "one": assert(common.id(Token{1}).code==1)\n', 'other.qq', '-k', 'one')
    assert kind_counts(one, 'function') == (1, 3) and kind_counts(one, 'instantiation') == (1, 2), one
    assert [(f, line) for f, line, *_ in misses(one, 'function')] == [('unused', 2), ('Shelf.get', 4)], one
    assert any(s['function'] == 'id<other.Token>' for s in one['uncovered']), one

    # A local type with the same spelling must not rename a shared instantiation.
    imports = 'import common\nimport shared\n'
    body = 'assert(common.id(shared.Token{1}).code==1)\n'
    other.write_text(imports + 'struct Token: value str\ntest "other": ' + body, encoding='utf-8')
    same = check(imports + 'test "one": ' + body, 'other.qq', '-k', 'one')
    assert kind_counts(same, 'function') == (1, 3) and kind_counts(same, 'instantiation') == (1, 1), same


def misses(data, kind):
    return [(s['function'], s['line'], s['column'], s.get('outcome')) for s in data['uncovered'] if s['kind'] == kind]


def check_control(check, root):
    info = root / 'control.info'
    partial = check(CONTROL, '-k', 'zero', '--lcov', info)
    assert kind_counts(partial, 'statement') == (9, 16), partial
    assert kind_counts(partial, 'branch') == (4, 10), partial
    assert kind_counts(partial, 'match_arm') == (1, 3), partial
    assert misses(partial, 'match_arm') == [('classify', 4, 3, None), ('classify', 5, 3, None)], partial
    assert ('classify', 3, 29, None) in misses(partial, 'statement'), partial
    assert ('single', 13, 11, 'true') in misses(partial, 'branch'), partial
    records = info.read_text(encoding='utf-8').splitlines()
    # One multi-pattern arm counts once. Untested decisions differ from missed alternatives.
    assert 'BRF:13' in records and 'BRH:5' in records and 'DA:4,0' in records, records
    edges = [row[5:].split(',') for row in records if row.startswith('BRDA:')]
    arms = [e for e in edges if e[0] == '2']
    assert len({e[1] for e in arms}) == 1 and [e[3] for e in arms] == ['1', '0', '0'], records
    assert [e[3] for e in edges if e[0] == '9'] == ['-', '-'], records
    full = check(CONTROL, '--min-coverage', '100', selected=2)
    assert not full['uncovered'] and full['total'] == 32, full


def check_branches(check):
    # The tick counter detects double evaluation and execution of a skipped operand.
    absent = check(LOGIC, '-k', 'none')
    assert kind_counts(absent, 'branch') == (8, 16), absent
    missed = misses(absent, 'branch')
    assert ('logic', 3, 6, 'rhs') in missed and ('logic', 3, 17, 'skip') in missed, missed
    full = check(LOGIC, selected=2)
    assert misses(full, 'branch') == [('init', 14, 6, 'none')], full
    # A break bypasses normal exhaustion. Fast scan and range lowering must keep body probes.
    early = check(LOOPS, '--release', '-k', 'early')
    assert kind_counts(early, 'statement') == (16, 16), early
    assert misses(early, 'branch') == [('range', 8, 2, 'exit')], early
    full = check(LOOPS, '--release', '--min-coverage=100', selected=2)
    assert kind_counts(full, 'branch') == (16, 16), full


def check_lowering(check):
    # Neither a first-item match nor a false left operand may evaluate the division.
    lazy = check(LAZY, '-k', 'skip')
    assert kind_counts(lazy, 'branch') == (4, 12), lazy
    assert misses(lazy, 'branch') == [
        ('inside', 2, 13, 'rhs'), ('inside', 2, 17, 'rhs'), ('inside', 2, 17, 'skip'),
        ('inspect', 3, 32, 'skip'), ('inspect', 3, 34, 'skip'),
        ('member', 4, 30, 'rhs'), ('member', 4, 34, 'rhs'), ('member', 4, 34, 'skip'),
    ], lazy
    full = check(LAZY, '--release', '--min-coverage=100', selected=2)
    assert kind_counts(full, 'branch') == (12, 12), full

    # All three optional projections start at h. Each operator needs its own site.
    chain = check(FIELDS, '-k', 'first')
    assert kind_counts(chain, 'branch') == (1, 6), chain
    assert [m[2] for m in misses(chain, 'branch')] == [24, 29, 29, 32, 32], chain
    assert not check(FIELDS, selected=4)['uncovered']

    # Type erasure wraps a moved lambda in a factory. Reflection wraps a block in a match.
    owned = check(OWNED, '-k', 'first')
    assert kind_counts(owned, 'function') == (2, 2), owned
    assert misses(owned, 'branch') == [('<lambda@2:18>', 2, 31, 'false')], owned
    expanded = check(REFLECTION, '--min-coverage=100')
    assert kind_counts(expanded, 'match_arm') == (0, 0), expanded


def check_generic(check, root):
    info = root / 'generic.info'
    one = check(GENERIC, '-k', 'str', '--lcov', info)
    assert kind_counts(one, 'function') == (2, 2) and kind_counts(one, 'instantiation') == (2, 4), one
    assert [s[0] for s in misses(one, 'instantiation')] == ['pick<int>', 'Box<int>.get'], one
    records = info.read_text(encoding='utf-8').splitlines()
    assert 'FNF:2' in records and 'FNH:2' in records and 'BRF:4' in records and 'BRH:1' in records, records
    full = check(GENERIC, selected=2)
    assert kind_counts(full, 'instantiation') == (4, 4), full
    assert misses(full, 'branch') == [('pick<int>', 1, 32, 'false'), ('pick<str>', 1, 32, 'true')], full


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
        check_control(check, root)
        check_branches(check)
        check_lowering(check)
        check_lcov(check, root)
        check_generic(check, root)
    print('native coverage locations passed')


if __name__ == '__main__':
    main()
