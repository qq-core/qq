"""Check failure, propagation and handler locations across native and interpreter runs."""

from test_cli_coverage import kind_counts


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

    # Both inline handlers forward the same remaining tag. The bangs are distinct source sites.
    for case, col in (('first', 55), ('second', 30)):
        chain = check(IMPLICIT, '-k', case)
        assert kind_counts(chain, 'error') == (2, 8), chain
        assert [e for e in errors(chain) if e[4] == 'propagate'] == [('work', 10, col, 'bad', 'propagate')], chain
    assert not errors(check(IMPLICIT, selected=3))
