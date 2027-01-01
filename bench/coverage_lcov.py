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
