"""Check how source decisions map to LCOV lines and branches."""

from test_cli_coverage import kind_counts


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
    assert missed == {7: 'rhs', 10: 'rhs', 13: 'rhs', 16: 'rhs', 19: 'none', 22: 'none', 23: 'rhs',
                     27: 'none', 33: 'false'}, missed
    assert 'BRF:18' in lines and 'BRH:9' in lines, lines
    assert all(f'DA:{n},0' in lines for n in (7, 10, 13, 16, 19, 27, 33)), lines
    assert all(f'DA:{n},1' in lines for n in (1, 22, 23)) and 'LH:23' in lines, lines
    full = check(MULTILINE, '--min-coverage', '100', '--release', '--lcov', info, selected=2)
    lines = info.read_text(encoding='utf-8').splitlines()
    assert not full['uncovered'] and kind_counts(full, 'branch') == (18, 18), full
    assert 'LH:33' in lines and 'BRH:18' in lines, lines
    check(MULTILINE, '-k', 'take', '--lcov', info)
    lines = info.read_text(encoding='utf-8').splitlines()
    assert 'DA:31,1' in lines and 'DA:33,1' in lines, lines
    assert len([s for s in lines if s.startswith('BRDA:31,')]) == 2, lines

    # Acquiring a temporary owner introduces a one-pass loop and a selection.
    # Count the source fallback once, preserving the real loop's exhaustion.
    for text in (ITERATORS, ITERATORS.replace('Bag.close(): _=text', '')):
        partial = check(text, '-k', 'first', '--lcov', info)
        rows = [(s['line'], s.get('outcome')) for s in partial['uncovered'] if s['function'] == 'run']
        assert rows == [(14, 'none'), (16, 'catch'), (17, None), (19, 'false'), (20, None)], partial
        lines = info.read_text(encoding='utf-8').splitlines()
        assert all(f'DA:{n},0' in lines for n in (14, 17, 20)), lines
    full = check(ITERATORS, '--min-coverage=100', '--lcov', info, selected=2)
    assert not full['uncovered'] and kind_counts(full, 'error') == (2, 2), full
    lines = info.read_text(encoding='utf-8').splitlines()
    assert 'BRF:14' in lines and 'BRH:14' in lines, lines
    assert all(f'DA:{n},1' in lines for n in (14, 17, 20)), lines

    # The match token has no statement on its line. Include it even when
    # neither arm ran, and keep its DA record between the binding and arms.
    for selected, hit in (('positive', 1), ('zero', 0)):
        check(VALUE_MATCH, '-k', selected, '--lcov', info)
        lines = info.read_text(encoding='utf-8').splitlines()
        assert [row for row in lines if row.startswith('DA:')] == [
            'DA:1,1', 'DA:2,1', f'DA:3,{hit}', f'DA:4,{hit}', f'DA:5,{hit}', 'DA:6,0', f'DA:8,{hit}'
        ], lines
        assert 'LF:7' in lines and f'LH:{2 + hit * 4}' in lines, lines
