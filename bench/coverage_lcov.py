"""LCOV input lines for short-circuit expressions and loop headers."""

from coverage_cases import coverage_report


def check_inputs(invoke, root, artifact):
    def records(case, target):
        result = invoke('--coverage', '-t', target, '-k', case, '--lcov', artifact, source=source.name)
        report = coverage_report(result, selected=1, target=target)
        return report, (root / artifact).read_text(encoding='utf-8').splitlines()

    # The first comparison reads both inputs even when it skips the next item.
    source = root / 'lazy.qq'
    source.write_text("""\
read(x ?int) bool:
 n=(
  x ?? 3
 )
 y=(
  n in
   1,
    3
 )
 y
test "first": assert(read(1))
test "last": assert(read(none))
test "idle": assert(true)
""", encoding='utf-8')
    for target in ('native', 'interp'):
        for case, called, last in (('idle', 0, 0), ('first', 1, 0), ('last', 1, 1)):
            _, rows = records(case, target)
            expected = [f'DA:{line},{called}' for line in (1, 2, 3, 5, 6, 7)]
            expected.extend((f'DA:8,{last}', f'DA:10,{called}'))
            if [row for row in rows if row.startswith('DA:')] != expected or 'BRF:4' not in rows:
                raise AssertionError((target, case, rows))

    # The lower bound can return before the upper bound runs. Either can exit before the loop test.
    source.write_text("""\
scan(a,b ?uint) ?uint:
 n=0
 for i in (
  a
  ?
 )..(
  b
  ?
 ):
  n+=i
 while (
  n<3
 ):
  n++
 for c in (
  "z"
 ):
  n+=c as uint
 n
test "idle": assert(true)
test "lower": assert(scan(none,2)==none)
test "upper": assert(scan(0,none)==none)
test "empty": assert(scan(2,2)==125)
test "full": assert(scan(0,3)==125)
""", encoding='utf-8')
    for target in ('native', 'interp'):
        for case, low, high, ready in (
            ('idle', 0, 0, 0), ('lower', 1, 0, 0), ('upper', 1, 1, 0), ('empty', 1, 1, 1), ('full', 1, 1, 1),
        ):
            report, rows = records(case, target)
            expected = [f'DA:4,{low}', f'DA:7,{high}', f'DA:12,{ready}', f'DA:16,{ready}', 'BRF:10']
            expected.extend(f'BRDA:3,0,{i},-' for i in range(2) if not ready)
            if not set(expected).issubset(rows) or report['total'] != 19:
                raise AssertionError((target, case, report, rows))

    # A filter can return after reading its input but before the comparison.
    source.write_text("""\
pick(top uint,x ?uint) ?uint:
 for i..top if (
  x
  ?? return none
 )==i:
  return i
 top
test "empty": assert(pick(0,none)==0)
test "early": assert(pick(1,none)==none)
test "done": assert(pick(2,1)==1)
""", encoding='utf-8')
    for target in ('native', 'interp'):
        for case, entered, outcome in (('empty', 0, '-'), ('early', 1, '-'), ('done', 1, '1')):
            report, rows = records(case, target)
            expected = [f'DA:3,{entered}', f'DA:4,{entered}', f'DA:6,{int(case == "done")}']
            expected.extend(f'BRDA:3,1,{i},{outcome}' for i in range(2))
            if not set(expected).issubset(rows) or report['total'] != 11:
                raise AssertionError((target, case, report, rows))

    # The first call can propagate before the outer question mark or the next call.
    source.write_text("""\
fetch(ok bool) int!bad:
 if !ok: fail bad
 7
add(x int) int!bad: x+1
total(ok bool) int!bad: return (
 add(
  fetch(ok)?
 )
 ?
 +
 fetch(true)?
)
test "success": assert(total(true)?==15)
test "failure": assert((total(false) !bad: 9)==9)
test "idle": assert(true)
""", encoding='utf-8')
    for target in ('native', 'interp'):
        for case, entered, done, errors in (('success', 1, 1, 0), ('failure', 1, 0, 2), ('idle', 0, 0, 0)):
            report, rows = records(case, target)
            expected = (f'DA:6,{entered}', f'DA:7,{entered}', f'DA:9,{done}', f'DA:11,{done}')
            if not set(expected).issubset(rows) or report['total'] != 14 or report['by_kind']['error']['hit'] != errors:
                raise AssertionError((target, case, report, rows))

    # The catch tag and the remaining propagation are distinct source locations.
    source.write_text("""\
read(code uint) int!bad|err:
 if code==1: fail bad
 if code==2: fail err
 7
wrap(code uint) int!err: return (
 read(code)
 catch {bad: 9}
 ?
)
test "success": assert(wrap(0)?==7)
test "caught": assert(wrap(1)?==9)
test "failure": assert((wrap(2) !err: 8)==8)
""", encoding='utf-8')
    for target in ('native', 'interp'):
        for case in ('success', 'caught', 'failure'):
            _, rows = records(case, target)
            expected = ('DA:6,1', f'DA:7,{int(case == "caught")}', f'DA:8,{int(case != "caught")}')
            if not set(expected).issubset(rows):
                raise AssertionError((target, case, rows))

    # The outer call can be skipped entirely or stop between two argument calls.
    source.write_text("""\
mut calls int=0
tick(x int) int uses state:
 calls+=x
 x
sum(a,b,c int) int: a+b+c
read(ready bool,x ?int) ?bool uses state:
 ready&&sum(
  tick(1),
  x?,
  tick(2))==10
test "skip": assert(read(false,7)==false&&calls==0)
test "full": assert(read(true,7)==true&&calls==3)
test "exit": assert(read(true,none)==none&&calls==1)
""", encoding='utf-8')
    for target in ('native', 'interp'):
        for case, first, last in (('skip', 0, 0), ('full', 1, 1), ('exit', 1, 0)):
            report, rows = records(case, target)
            expected = (f'DA:8,{first}', f'DA:9,{first}', f'DA:10,{last}', f'FNDA:{last},sum', 'BRF:4')
            if not set(expected).issubset(rows) or report['total'] != 12:
                raise AssertionError((target, case, report, rows))
