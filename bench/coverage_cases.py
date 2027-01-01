"""Shared test coverage commands, reports and source cases."""

import argparse
import json
import os
from pathlib import Path
import subprocess


ENTRIES_SOURCE = 'entries.qq'


def parse_args(description):
    parser = argparse.ArgumentParser(description=description)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda arg: Path(arg).resolve(), required=True)
    return parser.parse_args()


def run(compiler, root, sdk, *args, source=ENTRIES_SOURCE, command='test'):
    return subprocess.run(
        [compiler, command, '--json', source, *args],
        cwd=root, env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, text=True, timeout=45,
    )


LAZY = """\
inside(x,a bool,d int) bool:
 x in true,(a&&(1/d>0))
inspect(a,b,c,d int) bool: a<b<c<d
member(x str) bool: x in "a","b","c"
test "skip":
 assert(member("a"))
 assert(inside(true,true,0))
 assert(inspect(1,2,3,4))
test "evaluate":
 assert(member("b"))
 assert(!member("z"))
 assert(inside(false,false,0))
 assert(!inside(false,true,1))
 assert(!inspect(2,1,3,4))
 assert(!inspect(1,3,2,4))
"""

MULTILINE = """\
mut calls int=0
tick() int uses state:
 calls+=1
 3
both(a bool) bool uses state:
 (a&&
  tick()==3)
either(a bool) bool uses state:
 (a||
  tick()==3)
member(n int) bool uses state:
 (n in 1,
  tick())
ordered(n int) bool uses state:
 (n<2<
  tick())
fallback(x ?int) int uses state:
 (x ??
  tick())
forward(x ?int) ?int:
 (x
  ?)
inline(a bool) bool uses state: a&&tick()==3
assign(x ?int) bool uses state:
 y=x
 y ??= (
  tick())
 y!=none
guard(flag bool) int uses state:
 (
  flag
 ) else return (
  tick())
 7
require(flag bool) int!bad(int) uses state:
 flag else fail bad(
  tick())
 7

test "skip":
 calls=0
 assert(!both(false)&&either(true)&&member(1)&&!ordered(2))
 assert(fallback(7)==7&&(forward(4) ?? 0)==4&&!inline(false))
 assert(assign(7)&&guard(true)==7)
 assert(require(true)?==7)
 assert(calls==0)
test "take":
 calls=0
 assert(both(true)&&either(false)&&member(3)&&ordered(1))
 assert(fallback(none)==3&&forward(none)==none&&inline(true))
 assert(assign(none)&&guard(false)==3)
 got=require(false) catch bad(n): n
 assert(got==3&&calls==9)
"""

ITERATORS = """\
struct Bag: text str
Bag.close(): _=text
pack(text str) Bag: Bag{text}
maybe(ok bool) ?Bag:
 if ok: return Bag{"a"}
 none
make(ok bool) Bag!bad:
 ok else bad
 Bag{"a"}
run(flag bool) uint:
 named=Bag{"b"}
 sum uint=0
 for b in (maybe(flag) ??
  named
 ).text: sum+=b as uint
 for b in (make(flag) !bad: (
  named
 )).text: sum+=b as uint
 for b in (if flag: pack("a").text else {
  pack("b").text
 }): sum+=b as uint
 sum
test "first": assert(run(true)==291)
test "second": assert(run(false)==294)
"""


VALUE_MATCH = """\
amount(n int) int:
 if n==0: return 0
 value int=(
  match n>0 {
   true => 1
   false => 0
 })
 value
test "positive": assert(amount(5)==1)
test "zero": assert(amount(0)==0)
"""


def check_lcov(check, root):
    info = root / 'lines.info'

    def records():
        return info.read_text(encoding='utf-8').splitlines()

    def require(lines, *expected):
        if not set(expected).issubset(lines):
            raise AssertionError(lines)

    # A partial match can evaluate the first operand and select no arm.
    subject = """\
mut calls int=0
mark(b bool) bool uses state:
 calls+=1
 b
choose(x int) int uses state:
 if x<0: return 0
 m int=(
  match (
   mark(x>0)&&
   mark(x>1)
  ) {true => 1}
 )
 m
test "bypass": assert(choose(-1)==0&&calls==0)
test "skip": assert(choose(0)==0&&calls==1)
test "both": assert(choose(2)==1&&calls==2)
"""
    for case, left, right, taken in (('bypass', 0, 0, '-'), ('skip', 1, 0, '0'), ('both', 1, 1, '1')):
        partial = check(subject, '-k', case, '--lcov', info)
        if partial['total'] != 15 or kind_counts(partial, 'match_arm') != (right, 1):
            raise AssertionError(partial)
        require(records(), f'DA:8,{left}', f'DA:9,{left}', f'DA:10,{right}', f'BRDA:8,1,0,{taken}', 'BRF:5')

    # Entering the subject can return from the function before any pattern runs.
    early = """\
choose(n ?int) int:
 m int=(
  match (
   n ?? return 7
  ) {0 => 11}
 )
 m
test "exit": assert(choose(none)==7)
test "miss": assert(choose(2)==0)
"""
    for case, taken in (('exit', '-'), ('miss', '0')):
        check(early, '-k', case, '--lcov', info)
        require(records(), 'DA:3,1', 'DA:4,1', f'BRDA:3,0,0,{taken}')

    coverage = check(MULTILINE, '-k', 'skip', '--lcov', info)
    lines = records()
    # A skipped operand is still a branch hit. A separate operator or
    # statement on the same line can independently contribute a line hit.
    missed = {s['line']: s['outcome'] for s in coverage['uncovered'] if s['kind'] == 'branch'}
    if not (
        missed == {7: 'rhs', 10: 'rhs', 13: 'rhs', 16: 'rhs', 19: 'none', 22: 'none', 23: 'rhs',
                     27: 'none', 33: 'false', 36: 'false'}
    ):
        raise AssertionError(missed)
    failure = [(s['kind'], s['line']) for s in coverage['uncovered'] if s['function'] == 'require']
    if sorted(failure) != [('branch', 36), ('error', 36), ('statement', 37)]:
        raise AssertionError(failure)
    require(lines, 'BRF:20', 'BRH:10', 'LH:26', *(f'DA:{n},0' for n in (7, 10, 13, 16, 19, 27, 33, 37)),
            *(f'DA:{n},1' for n in (1, 22, 23)))
    full = check(MULTILINE, '--min-coverage', '100', '--release', '--lcov', info, selected=2)
    lines = records()
    if full['uncovered'] or kind_counts(full, 'branch') != (20, 20):
        raise AssertionError(full)
    require(lines, 'LH:37', 'BRH:20')
    check(MULTILINE, '-k', 'take', '--lcov', info)
    lines = records()
    require(lines, 'DA:31,1', 'DA:33,1', 'DA:37,1')
    if not (len([s for s in lines if s.startswith('BRDA:31,')]) == 2):
        raise AssertionError(lines)

    # Acquiring a temporary owner introduces a one-pass loop and a selection.
    # Count the source fallback once, preserving the real loop's exhaustion.
    for text in (ITERATORS, ITERATORS.replace('Bag.close(): _=text', '')):
        partial = check(text, '-k', 'first', '--lcov', info)
        rows = [(s['line'], s.get('outcome')) for s in partial['uncovered'] if s['function'] == 'run']
        if not (rows == [(14, 'none'), (16, 'catch'), (17, None), (19, 'false'), (20, None)]):
            raise AssertionError(partial)
        require(records(), *(f'DA:{n},0' for n in (14, 17, 20)))
    full = check(ITERATORS, '--min-coverage=100', '--lcov', info, selected=2)
    if not (not full['uncovered'] and kind_counts(full, 'error') == (2, 2)):
        raise AssertionError(full)
    require(records(), 'BRF:14', 'BRH:14', *(f'DA:{n},1' for n in (14, 17, 20)))

    # Count the filter decision once. Its generated if and continue are implicit.
    filtered = check("""\
struct Steps: left uint
Steps.next() ?uint:
 if left==0: return none
 left-=1
 left
count(n uint) uint:
 total=0
 for x in Steps{n} if x<2:
  total+=1
 total
test "accept": assert(count(2)==2)
""", '--lcov', info)
    if kind_counts(filtered, 'statement') != (8, 8) or kind_counts(filtered, 'branch') != (5, 6):
        raise AssertionError(filtered)
    require(records(), 'BRF:6', 'BRH:5')

    # The match token has no statement on its line. Include it even when
    # neither arm ran, and keep its DA record between the binding and arms.
    for selected, hit in (('positive', 1), ('zero', 0)):
        check(VALUE_MATCH, '-k', selected, '--lcov', info)
        lines = records()
        expected = ['DA:1,1', 'DA:2,1', f'DA:3,{hit}', f'DA:4,{hit}', f'DA:5,{hit}', 'DA:6,0', f'DA:8,{hit}']
        if [row for row in lines if row.startswith('DA:')] != expected:
            raise AssertionError(lines)
        require(lines, 'LF:7', f'LH:{2 + hit * 4}')

    # Reading y covers its line even when y itself skips the inner fallback.
    optional = """\
read(x,y ?int) int:
 z=x ?? return (
  y ?? 7)
 z
test "present": assert(read(1,2)==1)
test "absent": assert(read(none,2)==2)
"""
    for case, hit, missed in (
        ('present', 0, [(3, 3, 'none'), (3, 8, 'none'), (3, 8, 'some')]),
        ('absent', 1, [(2, 6, 'some'), (3, 8, 'none')]),
    ):
        result = check(optional, '-k', case, '--lcov', info)
        rows = [(s['line'], s['column'], s['outcome']) for s in result['uncovered'] if s['kind'] == 'branch']
        if rows != missed:
            raise AssertionError(rows)
        lines = records()
        require(lines, 'DA:2,1', f'DA:3,{hit}', 'BRF:4')
        if len([s for s in lines if s.startswith('BRDA:2,')]) != 2:
            raise AssertionError(lines)


def case_report(result, *, code, total, failed, cases=None):
    if not (result.returncode == code):
        raise AssertionError(result)
    report = json.loads(result.stdout)
    if not ((report['total'], report['passed'], report['failed']) == (total, total - failed, failed)):
        raise AssertionError(result)
    if cases is not None:
        if not ([(case['name'], case['ok']) for case in report.get('cases', [])] == cases):
            raise AssertionError(result)
    return report


def coverage_report(result, *, code=0, selected, failed=0, complete=True, cases=None, target='native'):
    coverage = case_report(result, code=code, total=selected, failed=failed, cases=cases)['coverage']
    if not (coverage['target'] == target and coverage['complete'] is complete):
        raise AssertionError(coverage)
    if not (coverage['selected_tests'] == selected):
        raise AssertionError(coverage)
    return coverage


def kind_counts(coverage, kind):
    data = coverage['by_kind'][kind]
    if not ('percent' in data):
        raise AssertionError(coverage)
    return data['hit'], data['total']


def check_binding_while(invoke, root, artifact):
    source = 'binding.qq'
    (root / source).write_text("""\
mut trace=0
struct Token: digit uint
Token.close() uses state: trace=trace * 10+digit

next(ready bool) ?Token: if ready: Token{2} else: none

probe(transfer bool) uint uses state:
 trace=0
 for i..2:
  ran=false
  while token=next(!ran) inv (if transfer&&ran {continue} else {true}):
   defer: trace=trace * 10+1
   ran=true
   continue
  trace=trace * 10+3
 trace

test "transfer": assert(probe(true)==1212)
test "exhaust": assert(probe(false)==123123)
""", encoding='utf-8')
    flags = ('--coverage', '-t', 'interp', '--lcov', artifact.name)
    def binding_report(*filters, selected):
        result = invoke(*flags, *filters, source=source)
        if result.returncode != 0:
            raise AssertionError(result)
        return coverage_report(result, selected=selected, target='interp')

    transfer = binding_report('-k', 'transfer', selected=1)
    exits = [
        (site['function'], site['line']) for site in transfer['uncovered']
        if site['kind'] == 'branch' and site.get('outcome') == 'exit'
    ]
    if exits != [('probe', 11)]:
        raise AssertionError(f'Unexpected uncovered loop exits: {exits!r}')
    full = binding_report(selected=2)
    if kind_counts(full, 'branch') != (10, 10) or not full['lcov_written']:
        raise AssertionError(f'Incomplete binding-while branch coverage: {full!r}')
    if 'BRH:10' not in artifact.read_text(encoding='utf-8').splitlines():
        raise AssertionError('Missing binding-while branch hit count in LCOV')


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

IMPLICIT = """\
struct Item: i int,j int
open(i int) Item!bad|skip:
 if i<0: fail skip
 i!=0 else bad
 Item{i,1}
Item.more() int!bad|skip:
 if i>5: fail skip
 i!=1 else bad
 i
work(i int) int!bad: open(i) !skip: {return 1}.more() !skip: {return 2}
test "first": assert((work(0) !bad: 100)==100)
test "second": assert((work(1) !bad: 101)==101)
test "others":
 assert(work(-1)?==1)
 assert(work(7)?==2)
 assert(work(3)?==3)
"""


def errors(coverage):
    return [(s['function'], s['line'], s['column'], s['error'], s['outcome'])
            for s in coverage['uncovered'] if s['kind'] == 'error']


def check_errors(check):
    low = check(ERRORS, '-k', 'low')
    if not (kind_counts(low, 'function') == (3, 4) and kind_counts(low, 'error') == (3, 10)):
        raise AssertionError(low)
    if not (
        errors(low) == [
        ('read', 3, 16, 'high', 'fail'),
        ('read', 4, 16, 'missing', 'fail'),
        ('rethrow', 7, 45, 'high', 'propagate'),
        ('rethrow', 7, 45, 'missing', 'propagate'),
        ('adjust', 10, 18, 'high', 'catch'),
        ('adjust', 10, 28, 'missing', 'catch'),
        ('never', 12, 26, 'unused', 'fail'),
    ]
    ):
        raise AssertionError(low)
    full = check(ERRORS, '--release', selected=3)
    if not (kind_counts(full, 'function') == (3, 4) and kind_counts(full, 'error') == (9, 10)):
        raise AssertionError(full)
    if not (errors(full) == [('never', 12, 26, 'unused', 'fail')]):
        raise AssertionError(full)

    # Both remaining tags share the wildcard token, even across a line break.
    wild = check(WILDCARD, '-k', 'first')
    if not (
        [e for e in errors(wild) if e[0] == 'safe'] == [
        ('safe', 7, 20, 'high', 'catch'), ('safe', 7, 20, 'missing', 'catch'),
    ]
    ):
        raise AssertionError(wild)

    for case, col in (('first', 37), ('second', 29)):
        chain = check(CHAIN, '-k', case)
        if not (kind_counts(chain, 'error') == (2, 4)):
            raise AssertionError(chain)
        if not ([e for e in errors(chain) if e[4] == 'propagate'] == [('work', 8, col, 'bad', 'propagate')]):
            raise AssertionError(chain)
    full = check(CHAIN, selected=3)
    # Aggregate equality appends a compiler helper after inventory collection.
    if not (kind_counts(full, 'function') == (4, 4) and not errors(full)):
        raise AssertionError(full)

    good = check(LAMBDA, '-k', 'good')
    if not (kind_counts(good, 'function') == (3, 3)):
        raise AssertionError(good)
    if not (
        any(name.startswith('<lambda@') and (line, tag, action) == (5, 'bad', 'catch')
               for name, line, _, tag, action in errors(good))
    ):
        raise AssertionError(good)

    # Both inline handlers forward the same remaining tag. The bangs are distinct source sites.
    for case, col in (('first', 55), ('second', 30)):
        chain = check(IMPLICIT, '-k', case)
        if not (kind_counts(chain, 'error') == (2, 8)):
            raise AssertionError(chain)
        if not ([e for e in errors(chain) if e[4] == 'propagate'] == [('work', 10, col, 'bad', 'propagate')]):
            raise AssertionError(chain)
    if not (not errors(check(IMPLICIT, selected=3))):
        raise AssertionError()
