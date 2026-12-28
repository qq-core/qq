"""Check how source decisions map to LCOV lines and branches."""

import json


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

test "skip":
 calls=0
 assert(!both(false)&&either(true)&&member(1)&&!ordered(2))
 assert(fallback(7)==7&&(forward(4) ?? 0)==4&&!inline(false))
 assert(assign(7)&&guard(true)==7)
 assert(calls==0)
test "take":
 calls=0
 assert(both(true)&&either(false)&&member(3)&&ordered(1))
 assert(fallback(none)==3&&forward(none)==none&&inline(true))
 assert(assign(none)&&guard(false)==3)
 assert(calls==8)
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
    coverage = check(MULTILINE, '-k', 'skip', '--lcov', info)
    lines = info.read_text(encoding='utf-8').splitlines()
    # A skipped operand is still a branch hit. A separate operator or
    # statement on the same line can independently contribute a line hit.
    missed = {s['line']: s['outcome'] for s in coverage['uncovered'] if s['kind'] == 'branch'}
    if not (
        missed == {7: 'rhs', 10: 'rhs', 13: 'rhs', 16: 'rhs', 19: 'none', 22: 'none', 23: 'rhs',
                     27: 'none', 33: 'false'}
    ):
        raise AssertionError(missed)
    if not ('BRF:18' in lines and 'BRH:9' in lines):
        raise AssertionError(lines)
    if not (all(f'DA:{n},0' in lines for n in (7, 10, 13, 16, 19, 27, 33))):
        raise AssertionError(lines)
    if not (all(f'DA:{n},1' in lines for n in (1, 22, 23)) and 'LH:23' in lines):
        raise AssertionError(lines)
    full = check(MULTILINE, '--min-coverage', '100', '--release', '--lcov', info, selected=2)
    lines = info.read_text(encoding='utf-8').splitlines()
    if not (not full['uncovered'] and kind_counts(full, 'branch') == (18, 18)):
        raise AssertionError(full)
    if not ('LH:33' in lines and 'BRH:18' in lines):
        raise AssertionError(lines)
    check(MULTILINE, '-k', 'take', '--lcov', info)
    lines = info.read_text(encoding='utf-8').splitlines()
    if not ('DA:31,1' in lines and 'DA:33,1' in lines):
        raise AssertionError(lines)
    if not (len([s for s in lines if s.startswith('BRDA:31,')]) == 2):
        raise AssertionError(lines)

    # Acquiring a temporary owner introduces a one-pass loop and a selection.
    # Count the source fallback once, preserving the real loop's exhaustion.
    for text in (ITERATORS, ITERATORS.replace('Bag.close(): _=text', '')):
        partial = check(text, '-k', 'first', '--lcov', info)
        rows = [(s['line'], s.get('outcome')) for s in partial['uncovered'] if s['function'] == 'run']
        if not (rows == [(14, 'none'), (16, 'catch'), (17, None), (19, 'false'), (20, None)]):
            raise AssertionError(partial)
        lines = info.read_text(encoding='utf-8').splitlines()
        if not (all(f'DA:{n},0' in lines for n in (14, 17, 20))):
            raise AssertionError(lines)
    full = check(ITERATORS, '--min-coverage=100', '--lcov', info, selected=2)
    if not (not full['uncovered'] and kind_counts(full, 'error') == (2, 2)):
        raise AssertionError(full)
    lines = info.read_text(encoding='utf-8').splitlines()
    if not ('BRF:14' in lines and 'BRH:14' in lines):
        raise AssertionError(lines)
    if not (all(f'DA:{n},1' in lines for n in (14, 17, 20))):
        raise AssertionError(lines)

    # The match token has no statement on its line. Include it even when
    # neither arm ran, and keep its DA record between the binding and arms.
    for selected, hit in (('positive', 1), ('zero', 0)):
        check(VALUE_MATCH, '-k', selected, '--lcov', info)
        lines = info.read_text(encoding='utf-8').splitlines()
        if not (
            [row for row in lines if row.startswith('DA:')] == [
            'DA:1,1', 'DA:2,1', f'DA:3,{hit}', f'DA:4,{hit}', f'DA:5,{hit}', 'DA:6,0', f'DA:8,{hit}'
        ]
        ):
            raise AssertionError(lines)
        if not ('LF:7' in lines and f'LH:{2 + hit * 4}' in lines):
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
