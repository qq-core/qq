#!/usr/bin/env python3
"""Compare native and interpreter probe locations across paths, test filters and specializations."""

import argparse
from pathlib import Path
import tempfile

from coverage_error_cases import check_errors, errors
from coverage_lcov_cases import LAZY, check_lcov, coverage_report, kind_counts
from test_cli_coverage import run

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

guard(n ?bool):
 if n ?? return: return

test "zero":
 guard(none)
 guard(true)
 assert(classify(0)==3)
 assert(choose(0)==1)
 assert(single(0)==0)
test "rest":
 guard(false)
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
    if not (kind_counts(one, 'function') == (1, 3) and kind_counts(one, 'instantiation') == (1, 2)):
        raise AssertionError(one)
    if not ([(f, line) for f, line, *_ in misses(one, 'function')] == [('unused', 2), ('Shelf.get', 4)]):
        raise AssertionError(one)
    if not (any(s['function'] == 'id<other.Token>' for s in one['uncovered'])):
        raise AssertionError(one)

    # A local type with the same spelling must not rename a shared instantiation.
    imports = 'import common\nimport shared\n'
    body = 'assert(common.id(shared.Token{1}).code==1)\n'
    other.write_text(imports + 'struct Token: value str\ntest "other": ' + body, encoding='utf-8')
    same = check(imports + 'test "one": ' + body, 'other.qq', '-k', 'one')
    if not (kind_counts(same, 'function') == (1, 3) and kind_counts(same, 'instantiation') == (1, 1)):
        raise AssertionError(same)

    # The effect can belong to the outer callable or to its result.
    body = 'width<T>(flag bool) uint: if flag: sizeof(T) else: 0\n'
    outer = 'test "outer": assert(common.width<Fn() (Fn() uint) uses io>(true)>0)\n'
    inner = 'test "inner": assert(common.width<Fn() (Fn() uint uses io)>(false)==0)\n'
    (root / 'common.qq').write_text(body, encoding='utf-8')
    other.write_text('import common\n' + inner, encoding='utf-8')
    info = root / 'effects.info'
    nested = check('import common\n' + outer, 'other.qq', '--lcov', info, selected=2)
    if not (kind_counts(nested, 'instantiation') == (2, 2) and kind_counts(nested, 'branch') == (2, 4)):
        raise AssertionError(nested)
    if not (
        {s['function'] for s in nested['uncovered']} == {
        'width<Fn() (Fn() uint) uses io>', 'width<Fn() Fn() uint uses io>',
    }
    ):
        raise AssertionError(nested)
    records = info.read_text(encoding='utf-8').splitlines()
    if not ('BRF:4' in records and 'BRH:2' in records):
        raise AssertionError(records)


def misses(data, kind):
    return [(s['function'], s['line'], s['column'], s.get('outcome')) for s in data['uncovered'] if s['kind'] == kind]


def check_control(check, root):
    info = root / 'control.info'
    partial = check(CONTROL, '-k', 'zero', '--lcov', info)
    if not (kind_counts(partial, 'statement') == (12, 19)):
        raise AssertionError(partial)
    if not (kind_counts(partial, 'branch') == (7, 14)):
        raise AssertionError(partial)
    if not (kind_counts(partial, 'match_arm') == (1, 3)):
        raise AssertionError(partial)
    if not (misses(partial, 'match_arm') == [('classify', 4, 3, None), ('classify', 5, 3, None)]):
        raise AssertionError(partial)
    if not (('classify', 3, 29, None) in misses(partial, 'statement')):
        raise AssertionError(partial)
    if not (('single', 13, 11, 'true') in misses(partial, 'branch')):
        raise AssertionError(partial)
    # Missing skips the outer condition. Only a present false value takes this edge.
    if not (('guard', 18, 5, 'false') in misses(partial, 'branch')):
        raise AssertionError(partial)
    records = info.read_text(encoding='utf-8').splitlines()
    # One multi-pattern arm counts once. Untested decisions differ from missed alternatives.
    if not ('BRF:17' in records and 'BRH:8' in records and 'DA:4,0' in records):
        raise AssertionError(records)
    edges = [row[5:].split(',') for row in records if row.startswith('BRDA:')]
    arms = [e for e in edges if e[0] == '2']
    if not (len({e[1] for e in arms}) == 1 and [e[3] for e in arms] == ['1', '0', '0']):
        raise AssertionError(records)
    if not ([e[3] for e in edges if e[0] == '9'] == ['-', '-']):
        raise AssertionError(records)
    full = check(CONTROL, '--min-coverage', '100', selected=2)
    if not (not full['uncovered'] and full['total'] == 40):
        raise AssertionError(full)


def check_branches(check):
    # The tick counter detects double evaluation and execution of a skipped operand.
    absent = check(LOGIC, '-k', 'none')
    if not (kind_counts(absent, 'branch') == (8, 16)):
        raise AssertionError(absent)
    missed = misses(absent, 'branch')
    if not (('logic', 3, 6, 'rhs') in missed and ('logic', 3, 17, 'skip') in missed):
        raise AssertionError(missed)
    full = check(LOGIC, selected=2)
    if not (misses(full, 'branch') == [('init', 14, 6, 'none')]):
        raise AssertionError(full)
    # A break bypasses normal exhaustion. Fast scan and range lowering must keep body probes.
    early = check(LOOPS, '--release', '-k', 'early')
    if not (kind_counts(early, 'statement') == (16, 16)):
        raise AssertionError(early)
    if not (misses(early, 'branch') == [('range', 8, 2, 'exit')]):
        raise AssertionError(early)
    full = check(LOOPS, '--release', '--min-coverage=100', selected=2)
    if not (kind_counts(full, 'branch') == (16, 16)):
        raise AssertionError(full)


def check_lowering(check):
    # Neither a first-item match nor a false left operand may evaluate the division.
    lazy = check(LAZY, '-k', 'skip')
    if not (kind_counts(lazy, 'branch') == (4, 12)):
        raise AssertionError(lazy)
    if not (
        misses(lazy, 'branch') == [
        ('inside', 2, 13, 'rhs'), ('inside', 2, 17, 'rhs'), ('inside', 2, 17, 'skip'),
        ('inspect', 3, 32, 'skip'), ('inspect', 3, 34, 'skip'),
        ('member', 4, 30, 'rhs'), ('member', 4, 34, 'rhs'), ('member', 4, 34, 'skip'),
    ]
    ):
        raise AssertionError(lazy)
    full = check(LAZY, '--release', '--min-coverage=100', selected=2)
    if not (kind_counts(full, 'branch') == (12, 12)):
        raise AssertionError(full)

    membership = """\
import std/str
tick(n *uint) str.Buf uses alloc:
 *n+=1
 str.buf_from("b")
temporary(s str,n *uint) bool uses alloc: str.buf_from(s) in "a",tick(n),"c"
casted(s str) bool uses alloc:
 use b=str.buf_from("a")
 s in b,"b","c"
test "first":
 n=0
 assert(temporary("a",&n)&&n==0&&casted("a"))
test "later":
 n=0
 assert(temporary("b",&n)&&casted("b"))
 assert(!temporary("z",&n)&&!casted("z")&&n==2)
"""
    early = check(membership, '-k', 'first')
    if not (kind_counts(early, 'branch') == (2, 8)
            and [m[3] for m in misses(early, 'branch')] == ['rhs', 'rhs', 'skip'] * 2):
        raise AssertionError(early)
    full = check(membership, '--release', '--min-coverage=100', selected=2)
    if kind_counts(full, 'branch') != (8, 8):
        raise AssertionError(full)

    # All three optional projections start at h. Each operator needs its own site.
    chain = check(FIELDS, '-k', 'first')
    if not (kind_counts(chain, 'branch') == (1, 6)):
        raise AssertionError(chain)
    if not ([m[2] for m in misses(chain, 'branch')] == [24, 29, 29, 32, 32]):
        raise AssertionError(chain)
    if not (not check(FIELDS, selected=4)['uncovered']):
        raise AssertionError()

    # Type erasure wraps a moved lambda in a factory. Reflection wraps a block in a match.
    owned = check(OWNED, '-k', 'first')
    if not (kind_counts(owned, 'function') == (2, 2)):
        raise AssertionError(owned)
    if not (misses(owned, 'branch') == [('<lambda@2:18>', 2, 31, 'false')]):
        raise AssertionError(owned)
    expanded = check(REFLECTION, '--min-coverage=100')
    if not (kind_counts(expanded, 'match_arm') == (0, 0)):
        raise AssertionError(expanded)


def check_initializers(check, root):
    # Startup calls run for every selection. Pure expressions only reach the
    # driver when a selected test uses the result.
    src = """\
read(x int) int!bad:
 x>=0 else bad
 x
mut START int = read(1) !bad: -1
mut DEFAULT int = read(-2) !bad: 3
mut VALUE int = match 1:
 0 => 12
 _ => 2
mut CAP int = if true:
 x int=5
 f=|| x+1
 f()
else: 8
mut LEFT bool = true && false
mut RIGHT bool = true || false
test "left": assert(!LEFT)
test "right": assert(RIGHT)
test "startup": assert(START==1&&DEFAULT==3&&VALUE==2&&CAP==6)
"""
    info = root / 'init.info'
    full = check(src, '--lcov', info, selected=3)
    if not (kind_counts(full, 'function') == (2, 2) and kind_counts(full, 'statement') == (14, 17)):
        raise AssertionError(full)
    if not (kind_counts(full, 'branch') == (5, 8) and kind_counts(full, 'error') == (2, 3)):
        raise AssertionError(full)
    if not (errors(full) == [('<init START>', 4, 26, 'bad', 'catch')]):
        raise AssertionError(full)
    if not (misses(full, 'match_arm') == [('<init VALUE>', 7, 2, None)]):
        raise AssertionError(full)
    records = info.read_text(encoding='utf-8').splitlines()
    if not ('FNF:2' in records and 'DA:7,0' in records and 'BRF:10' in records):
        raise AssertionError(records)
    # A skipped handler or right operand does not make the initializer line dead.
    if not (all(f'DA:{n},1' in records for n in (4, 5, 6, 14, 15))):
        raise AssertionError(records)
    left = check(src, '-k', 'left', '--lcov', info)
    if not ('DA:15,0' in info.read_text(encoding='utf-8').splitlines()):
        raise AssertionError(left)
    if not (kind_counts(left, 'branch') == (4, 8) and left['total'] == full['total']):
        raise AssertionError(left)
    startup = check(src, '--release', '-k', 'startup')
    if not (kind_counts(startup, 'branch') == (3, 8) and startup['total'] == full['total']):
        raise AssertionError(startup)

    # The unselected test is the only reader. Evaluating its fallback would trap.
    unused = check("""\
mut VALUE byte = ""?[2] ?? "a"["b".len]
read() uint: 7
test "skip": assert(read()==7)
test "use": _=VALUE
""", '-k', 'skip')
    if not (kind_counts(unused, 'branch') == (0, 2) and kind_counts(unused, 'function') == (1, 1)):
        raise AssertionError(unused)

    # Imported defaults and the operand of sizeof are absent from executable source.
    (root / 'defaults.qq').write_text('flag(enabled bool=true||false) bool: enabled\n', encoding='utf-8')
    explicit = check("""\
import defaults
mut A bool=defaults.flag()
mut N uint=sizeof(if true: 1 else: 2)
pick(x bool) bool: defaults.flag()&&defaults.flag(x||false)
test "first": assert(A&&N==8&&pick(true))
""")
    if not (kind_counts(explicit, 'statement') == (4, 4) and len(explicit['uncovered']) == 2):
        raise AssertionError(explicit)
    if not (misses(explicit, 'branch') == [('pick', 4, 37, 'skip'), ('pick', 4, 54, 'rhs')]):
        raise AssertionError(explicit)


def check_contracts(args, root):
    # Both predicates are provable. Release drops the invariant, and only the
    # native unchecked build also drops the precondition and postcondition.
    src = root / 'contracts.qq'
    src.write_text("""\
width(a,b const []uint) uint req 1<=a.len<=8 ens ret<=a.len&&ret<=b.len:
 n=if a.len<b.len: a.len else: b.len
 for i..n inv i<=a.len&&i<=b.len: assert(i<n)
 n

test "proved checks":
 a uint[3]
 b uint[2]
 assert(width(a,b)==2)
""", encoding='utf-8')

    def measure(target, *flags):
        result = run(args.qq, root, args.std, '--coverage', '-t', target, *flags, source=src.name)
        return coverage_report(result, selected=1, target=target)

    for target in ('native', 'interp'):
        debug = measure(target)
        if not (kind_counts(debug, 'branch') == (6, 10)):
            raise AssertionError(debug)
        checked = measure(target, '--release')
        if not (kind_counts(checked, 'branch') == (5, 8)):
            raise AssertionError(checked)
        if not (
            misses(checked, 'branch') == [
            ('width', 1, 44, 'skip'), ('width', 1, 62, 'skip'), ('width', 2, 7, 'true'),
        ]
        ):
            raise AssertionError(checked)
        unchecked = measure(target, '--release', '--unchecked')
        if target == 'interp':
            if not (unchecked == checked):
                raise AssertionError(unchecked)
        else:
            if not (kind_counts(unchecked, 'branch') == (3, 4)):
                raise AssertionError(unchecked)
            if not (misses(unchecked, 'branch') == [('width', 2, 7, 'true')]):
                raise AssertionError(unchecked)


def check_generic(check, root):
    info = root / 'generic.info'
    one = check(GENERIC, '-k', 'str', '--lcov', info)
    if not (kind_counts(one, 'function') == (2, 2) and kind_counts(one, 'instantiation') == (2, 4)):
        raise AssertionError(one)
    if not ([s[0] for s in misses(one, 'instantiation')] == ['pick<int>', 'Box<int>.get']):
        raise AssertionError(one)
    records = info.read_text(encoding='utf-8').splitlines()
    if not ('FNF:2' in records and 'FNH:2' in records and 'BRF:4' in records and 'BRH:1' in records):
        raise AssertionError(records)
    full = check(GENERIC, selected=2)
    if not (kind_counts(full, 'instantiation') == (4, 4)):
        raise AssertionError(full)
    if not (misses(full, 'branch') == [('pick<int>', 1, 32, 'false'), ('pick<str>', 1, 32, 'true')]):
        raise AssertionError(full)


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
            def test(*target):
                return run(args.qq, root, args.std, '--coverage', *target, *flags, source=source.name)

            native = coverage_report(test(), selected=selected)
            info = Path(flags[flags.index('--lcov') + 1]) if '--lcov' in flags else None
            if info:
                text = info.read_bytes()
                info.unlink()
            interp = coverage_report(test('-t', 'interp'), selected=selected, target='interp')
            if not (interp == {**native, 'target': 'interp'}):
                raise AssertionError((native, interp))
            if info:
                if not (info.read_bytes() == text):
                    raise AssertionError((text, info.read_bytes()))
            return native

        check_errors(check)
        check_types(check, root)
        check_control(check, root)
        check_branches(check)
        check_lowering(check)
        check_lcov(check, root)
        check_generic(check, root)
        check_initializers(check, root)
        check_contracts(args, root)
    print('native coverage locations passed')


if __name__ == '__main__':
    main()
