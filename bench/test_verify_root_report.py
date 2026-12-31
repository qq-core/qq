#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check root verifier output separately from checking and certification."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import re
import subprocess
import tempfile

if __package__:
    from . import test_safety_policy
else:
    import test_safety_policy


def require(condition, *detail):
    if not condition:
        raise AssertionError(*detail)


def check_option_delimiter(qq, cwd, settings):
    cwd.mkdir()

    def call(*args):
        result = subprocess.run([qq, 'verify', *args], cwd=cwd, env=settings,
                                capture_output=True, timeout=25)
        return result.returncode, result.stdout, result.stderr

    names = ('-entry.qq', '--', '--json', '--help', '--smt-dir')
    for i, name in enumerate(names):
        (cwd / name).write_text(f'probe{i}() uint ens ret == {i}: {i}\n', encoding='utf-8')

    for flags, paths, marker in (
        (('--json', '--root-only'), names[:1], b'"proved":1'),
        ((), names[1:], b'[proved] --:1 probe1 ens'),
    ):
        plain = call(*flags, *('./' + p for p in paths))
        literal = call(*flags, '--', *paths)
        if plain[0] != 0 or plain[2] or marker not in plain[1] or literal != plain:
            raise AssertionError((plain, literal))

    invalid = call('--unknown', '--', '--json')
    if invalid != (2, b'', b'qq verify: unknown flag --unknown\n'):
        raise AssertionError(invalid)
    missing = call('--json', '--smt-dir', '--', names[0])
    if missing[0] != 2 or missing[2] or b'missing value for --smt-dir' not in missing[1]:
        raise AssertionError(missing)


def check(qq, sdk, scratch):
    settings = dict(os.environ, QQ_STD=str(sdk), QQ_NO_CACHE='1')
    check_option_delimiter(qq, scratch / 'verify-option-delimiter', settings)

    def make(name, source, **siblings):
        project = scratch / name
        (project / 'src').mkdir(parents=True)
        (project / 'qq.toml').write_text(f'name="{name}"\nentry="src/main.qq"\n', encoding='utf-8')
        for module, body in dict(main=source, **siblings).items():
            (project / 'src' / f'{module}.qq').write_text(body, encoding='utf-8')
        return project

    def run(project, *opts, code, command='verify'):
        flags = () if command == 'safety' else ('--no-tests',)
        result = subprocess.run(
            [qq, command, *flags, *opts], cwd=project, env=settings,
            capture_output=True, text=True, timeout=25,
        )
        require(result.returncode == code and not result.stderr, result)
        return result.stdout

    def subset(project, visible, *opts, code, command='verify'):
        args = (*opts, '--json')
        args_kw = dict(code=code, command=command)
        everything = json.loads(run(project, *args, **args_kw))
        scoped = json.loads(run(project, '--root-only', *args, **args_kw))
        rows = everything.pop('obligations', [])
        selected = [r for r in rows if r['file'] is None or r['file'] in visible]
        omitted = Counter(r['status'] for r in rows if r not in selected)
        require(scoped.pop('obligations', []) == selected, scoped)
        require(scoped.pop('omitted') == {
            s: omitted[s] for s in ('proved', 'disproved', 'unknown', 'assumed')
        }, scoped)
        require(scoped == everything, (scoped, everything))
        return selected, omitted

    initializers = make(
        'verify-initializers',
        'mut Bound uint=if true {i=1; a uint[1]=[7]; a[i]} else {0}\n'
        'mut Div uint=if true {d=0; 8/d} else {1}\n'
        'mut Good uint=if true {a uint[1]=[7]; a[0]} else {0}\n',
    )
    rows, omitted = subset(initializers, {'src/main.qq'}, '--smt-dir', 'goals', code=1)
    require(not omitted and [(r['fn'], r['line'], r['kind'], r['status']) for r in rows] == [
        ('Bound', 1, 'bounds', 'disproved'), ('Div', 2, 'div', 'disproved'),
        ('Good', 3, 'bounds', 'proved'),
    ], rows)
    counts = json.loads(run(initializers, '--json', code=1))
    require(counts['elidable'] == 0, counts)
    goals = {p.name.split('_')[0] for p in (initializers / 'goals').glob('*.smt2')}
    require(goals == {'Bound', 'Div', 'Good'}, goals)
    policy = json.loads(run(initializers, '--json', '--require-proved', code=1, command='safety'))
    require(not policy['ok'] and (policy['proved'], policy['disproved']) == (1, 2), policy)

    uncertain = 'mut U uint=if true {a uint[1]=[2]; d=a[0]; 8/d} else {1}\n'
    main = 'import sibling\nmut C=sibling.value()\n' + uncertain
    imported = make('verify-init-import', main, sibling='value() uint: 4\n' + uncertain)
    rows, omitted = subset(imported, {'src/main.qq'}, code=0)
    require([(r['fn'], r['kind'], r['status']) for r in rows] == [
        ('U', 'bounds', 'proved'), ('U', 'div', 'unknown')
    ] and omitted == {'proved': 1, 'unknown': 1}, (rows, omitted))
    policy = json.loads(run(imported, '--json', '--require-proved', code=1, command='safety'))
    require(policy['policy_failures'] == ['--require-proved'] and policy['dependency_unresolved_obligations'] == 1, policy)
    start = main.index('/d') + 1
    require(policy['root_unresolved_locations'] == [
        {'file': 'src/main.qq', 'line': 3, 'column': uncertain.index('/d') + 2, 'kind': 'div', 'span': [start, start + 1]}
    ], policy)

    initializer_call = make('verify-init-call', 'import rules\nmut V=rules.positive(0)\n',
                            rules='positive(n uint) uint req n > 0: n\n')
    rows, omitted = subset(initializer_call, {'src/main.qq'}, code=1)
    require([(r['fn'], r['line'], r['kind'], r['status']) for r in rows] == [
        ('V', 2, 'req', 'disproved')
    ] and omitted == {'assumed': 1}, (rows, omitted))

    clean = make('verify-clean', 'import std/http\nmain() uint ens ret == 1: 1\n')
    rows, omitted = subset(clean, {'src/main.qq'}, '--brief', code=0)
    require(not rows and omitted['unknown'] > 10, (rows, omitted))
    rows, _ = subset(clean, {'src/main.qq'}, code=0)
    require(any(r['fn'] == 'main' and r['status'] == 'proved' for r in rows), rows)
    rows, omitted = subset(clean, {'src/main.qq', 'std/http.qq'}, './src/main.qq', 'std/http',
                           code=0, command='v')
    require(rows and {r['file'] for r in rows} == {'std/http.qq'} and omitted['unknown'] > 0, rows)

    dependency = make(
        'verify-dependency',
        'import sibling\nscore() uint ens ret > 0: 1\nmain() uint: score() + sibling.score()\n',
        sibling='score() uint ens ret > 0: 0\n',
    )
    rows, omitted = subset(dependency, {'src/main.qq'}, '--brief', code=1)
    require(not rows and omitted == {'disproved': 1}, (rows, omitted))
    rows, omitted = subset(dependency, {'src/main.qq'}, code=1)
    require([(r['fn'], r['status']) for r in rows] == [('score', 'proved')], rows)
    require(omitted == {'disproved': 1}, omitted)
    rows, omitted = subset(dependency, {'src/main.qq', 'src/sibling.qq'}, '--brief',
                           './src/main.qq', 'src/./sibling.qq', code=1)
    require(len(rows) == 1 and rows[0]['file'] == 'src/sibling.qq' and not omitted, rows)
    brief = run(dependency, '--brief', code=1).splitlines()
    scoped = run(dependency, '--brief', '--root-only', code=1).splitlines()
    require(scoped == ['root report omitted 0 proved, 1 disproved, 0 unknown, 0 assumed obligations',
                      brief[-1]], scoped)

    unscoped_smt = dependency / 'unscoped'
    scoped_smt = dependency / 'scoped'
    for folder, flags in [(unscoped_smt, ()), (scoped_smt, ('--root-only',))]:
        folder.mkdir()
        run(dependency, '--smt-dir', str(folder), *flags, code=1)
    left = {p.name: p.read_bytes() for p in unscoped_smt.glob('*.smt2')}
    right = {p.name: p.read_bytes() for p in scoped_smt.glob('*.smt2')}
    require(len(left) >= 2 and left == right, (left.keys(), right.keys()))

    caller = make(
        'verify-caller', 'import rules\nmain() uint: rules.positive(0)\n',
        rules='positive(n uint) uint req n > 0: n\nextern sample(n uint) uint req n > 0 ens ret >= n\n',
    )
    for opts in [(), ('--brief', './src/main.qq', 'src/./main.qq')]:
        rows, omitted = subset(caller, {'src/main.qq'}, *opts, code=1)
        require([(r['file'], r['line'], r['kind'], r['status']) for r in rows] == [
            ('src/main.qq', 2, 'req', 'disproved')
        ], rows)
        require(omitted == ({} if opts else {'assumed': 3}), omitted)


    # SDK names describe shorthand and imports. Explicit files keep their input paths.
    broken = make('verify-diagnostic-paths', 'import std/broken_type\nmain(): _=broken_type.score()\n')
    diagnostic_sdk = scratch / 'diagnostic-sdk'
    diagnostic_sdk.mkdir()
    (diagnostic_sdk / '_sdk.qq').write_bytes((sdk / '_sdk.qq').read_bytes())
    type_src = diagnostic_sdk / 'broken_type.qq'
    type_src.write_text('score() uint: "text"\n', encoding='utf-8')
    (diagnostic_sdk / 'broken_parse.qq').write_text('broken\n', encoding='utf-8')
    literal = '../diagnostic-sdk/broken_type.qq'
    parse_literal = '../diagnostic-sdk/broken_parse.qq'
    paths = (
        ((literal,), literal, 'E116'),
        ((type_src.as_posix(),), type_src.as_posix(), 'E116'),
        (('std/broken_type',), 'std/broken_type.qq', 'E116'),
        (('src/main.qq',), 'std/broken_type.qq', 'E116'),
        (('src/main.qq', literal), literal, 'E116'),
        ((parse_literal,), parse_literal, 'E010'),
        (('std/broken_parse',), 'std/broken_parse.qq', 'E010'),
    )
    diagnostic_settings = dict(settings, QQ_STD=str(diagnostic_sdk))
    for command in ('verify', 'v'):
        for files, name, code in paths:
            result = subprocess.run(
                [qq, command, '--json', *files], cwd=broken, env=diagnostic_settings,
                capture_output=True, text=True, timeout=25,
            )
            require(result.returncode == 1 and not result.stderr, result)
            data = json.loads(result.stdout)
            require(data['ok'] is False, data)
            require({(row['file'], row['code']) for row in data['errors']} == {(name, code)}, result)

    # Change one input at a time without moving a site or changing its result.
    rules = ('LIMIT=3\n'
             'score(n uint) uint ens ret > 0: n+LIMIT\n'
             'extern sample(n uint) uint req n > 0\n'
             'test "skipped": assert(1==1)\n')
    main = 'import rules\nmain() uint: rules.score(2)\n'
    inputs = make('verify-inputs', main)

    def report(source, project=inputs):
        (project / 'src/rules.qq').write_text(source, encoding='utf-8')
        data = json.loads(run(project, '--json', '--root-only', code=0))
        return data.pop('cert'), data

    cert, result = report(rules)
    for old, new in [('=3', '=4'), ('n+LIMIT', 'n*LIMIT'), ('ret > 0', 'ret > 1'), ('n > 0', 'n > 1')]:
        changed, same = report(rules.replace(old, new))
        require(result == same and changed != cert, old, new, same)
    skipped = rules.replace(': assert(1==1)', ':\n value=2\n assert(value==2)')
    require(report(skipped) == (cert, result))
    require(report(rules, make('verify-moved', main)) == (cert, result))

    # A test-local function still contributes an obligation with --no-tests.
    scoped = (rules + 'test "callback":\n'
              ' f fn(uint) uint=|x uint| 10/(x+1)\n'
              ' assert(f(1)>0)\n')
    cert, result = report(scoped)
    require(result['unknown'] == result['omitted']['unknown'] == 1, result)
    changed, same = report(scoped.replace('x+1', 'x+2'))
    require(result == same and changed != cert, same)
    require(report(scoped.replace('1==1', '2==2')) == (cert, result))

    def exported(project):
        before = run(project, '--json', code=0)
        require(run(project, '--json', '--smt-dir', 'goals', code=0) == before)
        return project / 'goals'

    reads = make(
        'verify-reads',
        'read(a,other []uint,i,j i8,b bool) uint:\n'
        ' x=0\n if b:\n  y=a[i]\n  x=y+a[i]\n else:\n  x=a[i]\n'
        ' z=a[i]\n defer: _=a[i]\n i=j\n q=a[i]\n a=other\n x+z+q+a[i]\n'
        'main() uint: 0\n',
    )
    # Only the repeat in the first arm can reuse the checked signed read.
    bound = re.compile(r'\(and \(bvsge (v_[0-9_]+) #x0000000000000000\) \(bvult \1 (l_[0-9_]+)\)\)')
    goals = sorted(exported(reads).glob('read_bounds_s*.smt2'))
    require(len(goals) == 7, goals)
    operands = []
    for i, goal in enumerate(goals):
        lines = goal.read_text(encoding='utf-8').splitlines()
        terminal = lines[-3]
        prefix = '(assert (not '
        require(terminal.startswith(prefix) and terminal.endswith('))'), goal, terminal)
        term = terminal[len(prefix):-2]
        match = bound.fullmatch(term)
        require(match is not None, goal, term)
        operands.append(match.groups())
        earlier = [line[8:-1] for line in lines[:-3] if line.startswith('(assert ') and bound.fullmatch(line[8:-1])]
        require(earlier == ([term] if i == 1 else []), goal, earlier)
    require(len(set(operands[:5])) == 1, operands)
    i0, l0 = operands[4]
    i1, l1 = operands[5]
    i2, l2 = operands[6]
    require(i0 != i1 == i2 and l0 == l1 != l2, operands)

    # SMT bindings outlive the interval analysis slot limit.
    pad = ''.join(f' p{i}={i}\n' for i in range(64))
    wide = make(
        'verify-wide',
        'wide(a uint,s []uint,i,j i8) uint ens ret==a:\n' + pad +
        ' x=a\n y=x\n x,_=(4,2)\n t=s\n k=i\n first=t[k]\n second=t[k]\n k=j\n third=t[k]\n x+y\n'
        'clause(a uint) uint ens (if true {a=4;true} else {true}) ens ret==a: a\n'
        'option(a uint,x ?uint) ?uint ens (if true {a=4;true} else {true}):\n'
        ' y=x?\n assert(a==4)\n y\nmain() uint: 0\n',
    )
    goals = exported(wide)
    goal, = goals.glob('wide_ens_s*.smt2')
    text = goal.read_text(encoding='utf-8')
    # The copy retains the pre-unpack value. The sum reads the new version of x.
    names = re.findall(r'\(assert \(= (v_[0-9_]+) (v_[0-9_]+)\)\)', text)
    require(len(names) >= 2, names)
    (old, _), (copy, source) = names[:2]
    total = re.search(r'\(bvadd (v_[0-9_]+) (v_[0-9_]+)\)', text)
    require(source == old and total and total[2] == copy and total[1] != old, names, total)
    checks = [bound.findall(p.read_text(encoding='utf-8'))
              for p in sorted(goals.glob('wide_bounds_s*.smt2'))]
    require(len(checks) == 3 and list(map(len, checks)) == [1, 2, 1], checks)
    (ix, base), (changed, other) = checks[0] + checks[2]
    require(checks[1] == checks[0] * 2 and ix != changed and base == other, checks)

    # A clause sees the captured return value even after changing its source.
    clauses = sorted(goals.glob('clause_ens_s*.smt2'))
    require(len(clauses) == 2, clauses)
    text = clauses[-1].read_text(encoding='utf-8')
    ret, source = re.search(r'\(assert \(= (v_[0-9_]+) (v_[0-9_]+)\)\)', text).groups()
    current = re.search(r'\(assert \(= (v_[0-9_]+) #x0000000000000004\)\)', text)[1]
    require(source != current and f'(assert (not (= {ret} {current})))' in text, text)
    # Propagating none checks the clause on a separate path.
    goal, = goals.glob('option_assert_s*.smt2')
    text = goal.read_text(encoding='utf-8')
    require(text.count('(assert ') == 1 and '(assert (not (=' in text, text)

    # Entry and each continuing edge are alternatives, each with its own bindings.
    top = (1 << 64) - 1
    # The body ends with a true predicate for the current binding. The next one can fail.
    binding = ' inv (y==0||i==0):\n  if i==0: y=1\n  else: y=0\n y\n'
    binders = (
        'filtered() uint:\n y=0\n for i..3 if i<3' + binding +
        'values(xs const []uint) uint:\n y=0\n for i in xs if i<3' + binding +
        'last() uint:\n y=0\n' + pad + ' for i..=2' + binding +
        'elements(xs const []uint) uint:\n y=0\n' + pad + ' for i in xs' + binding +
        'pick(n uint) ?uint:\n if n>=3: return none\n n\n'
        'bound() uint:\n y=0\n turn=0\n' + pad + ' while i=pick(turn)' +
        binding.replace('  if i', '  turn++\n  if i')
    )
    loops = make(
        'verify-invariants',
        binders + 'paths(take bool) uint:\n' + pad +
        ' x=0\n for i..2 inv x==0:\n  if take:\n   x=1\n   continue\n  x=0\n x\n'
        'joined(take bool) uint:\n x=0\n for i..2 inv x<=1:\n  if take: x=1\n  else: x=0\n x\n'
        'after(take bool) uint:\n x=0\n for i..2 inv x==0:\n  if take: x=0\n  else: x=0\n  x=1\n x\n'
        'count() uint:\n x=0\n while x<2 inv x<=2:\n  x+=1\n x\n'
        # Include high local IDs and a pair straddling the interval analysis limit.
        'nested(take bool,n uint) uint:\n' + pad + ' x=0\n for i..2 inv x<=2:\n  for j..n:\n'
        '   if take: x=1\n   else: x=2\n x\n'
        'ranges(n uint) uint:\n x=0\n y=0\n for i..n inv x!=3&&y!=2:\n  for j..n:\n' +
        ''.join(f'   if j=={i}: x={v}\n' for i, v in enumerate((0, 1, 1, 2, 9))) +
        ''.join(f'   if j=={d}: y={top-d}\n' for d in range(0, 10, 2)) + ' x\n'
        'paired(take bool,n uint) uint:\n x=0\n' + pad + ' y=0\n for i..2 inv x==y:\n  for j..n:\n'
        '   if take:\n    x=1\n    y=1\n x\n'
        'interrupted(take bool,n uint) uint:\n x=0\n y=0\n for i..2 inv x==y:\n  for j..n:\n'
        '   x=1\n   if take: break\n   y=1\n x\n'
        'separate(a,b bool,n uint) uint:\n x=0\n y=0\n for i..2 inv x==y:\n  for j..n:\n'
        '   if a: x=1\n   if b: y=1\n x\n'
        'mixed(take bool,n uint) uint:\n' + pad + ' x=0\n for i..2 inv x<=1:\n  for j..2:\n   x=1\n   if take: x=n\n x\n'
        'counter() uint:\n x=0\n for i..3 inv x==i:\n  x+=1\n x\n'
        'stop() uint:\n x=0\n for i..2 inv x==0:\n  x=1\n  break\n x\n'
        'lastpair(a bool,n uint) uint:\n x=0\n y=1\n for i..3 inv x<y:\n  for j..n:\n'
        '   if a:\n    x=7\n    x=1\n    y=2\n   else:\n    y=2\n    x=y\n    y=3\n x\n'
        'lastvalue(a bool,n uint) uint:\n z=0\n for i..3 inv z<=9:\n  for j..n:\n   z=if a: 5 else: 9\n z\n'
        'cut(a bool,n uint) uint:\n x=0\n for i..3 inv x<=3:\n  for j..n:\n   x=7\n   if a: break\n   x=3\n x\n'
        'head() uint:\n a uint[3]=[0,0,0]\n s=0\n for i..3 inv a[i]==0:\n  s+=a[i]\n s\n'
        'quotient() uint:\n s=0\n for i..3 inv 10/(3-i)>0:\n  s+=10/(3-i)\n s\n'
        'indexed(xs []uint) uint:\n if xs.len==0: return 0\n for i..xs.len inv i<=xs.len:\n  xs[0]=0\n  xs[i]++\n xs[0]\n'
        'main() uint: 0\n',
    )
    goals = exported(loops)

    def loop_goals(name):
        files = sorted(goals.glob(f'{name}_s*.smt2'), key=lambda p: int(p.stem.rsplit('_s', 1)[1]))
        return [p.read_text(encoding='utf-8') for p in files]

    # Only the body can assume the strict bound. The invariant also runs at the endpoint.
    for name in ('head_bounds', 'quotient_div'):
        head, body = loop_goals(name)
        require('(assert (bvult ' not in head and '(assert (bvult ' in body, head, body)
    # An element write leaves the same length in the loop bound and the next access.
    _, body, _ = loop_goals('indexed_bounds')
    term = re.search(r'\(assert \(not (\(bvult v_[0-9_]+ l_[0-9_]+\))\)\)', body)[1]
    require(f'(assert {term})' in body, body)

    def invariant(name):
        text, = loop_goals(name + '_inv')
        return text

    text = invariant('paths')
    require(text.count('(assert (or') == 1 and text.count('(and ') == 3, text)
    # The continue edge assigns one. Fallthrough and entry each test a different zero.
    tested = re.findall(r'\(not \(= (v_[0-9_]+) #x0{16}\)\)', text)
    require(len(set(tested)) == len(tested) == 3, tested)
    values = [re.search(rf'\(= {name} #x0{{15}}([01])\)', text)[1] for name in tested]
    require(sorted(values) == ['0', '0', '1'], values)
    # A join immediately before preservation retains both assignments.
    text = invariant('joined')
    tested = re.findall(r'\(not \(bvule (v_[0-9_]+) #x0{15}1\)\)', text)
    require(len(set(tested)) == len(tested) == 3, text)
    require(all(re.search(rf'\(= {name} #x0{{15}}[01]\)', text) for name in tested), text)
    # A subsequent write supersedes those assignments.
    text = invariant('after')
    tested = re.findall(r'\(not \(= (v_[0-9_]+) #x0{16}\)\)', text)
    require(len(tested) == 2 and any(f'(= {name} #x0000000000000001)' in text for name in tested), text)
    text = invariant('count')
    new, old = re.search(r'\(= (v_[0-9_]+) \(bvadd (v_[0-9_]+) #x0{15}1\)\)', text).groups()
    require(new != old and f'(bvult {old} ' in text and f'(not (bvule {new} ' in text, text)
    # Both the outer head and inner exit can keep the previous value or take either literal.
    for name, limit, values in [('nested', 2, '12'), ('lastvalue', 9, '59'), ('cut', 3, '37')]:
        text = invariant(name)
        terms = re.findall(rf'\(not \(bvule (v_[0-9_]+) #x{limit:016x}\)\)', text)
        choices = re.findall(r'\(or \(= (v_[0-9_]+) (v_[0-9_]+)\)'
                             r' \(= \1 #x0{15}([0-9])\) \(= \1 #x0{15}([0-9])\)\)', text)
        require(len(terms) == len(choices) == 2 and all(sorted(a + b) == list(values) for _, _, a, b in choices), text)
        entry, step = terms
        (head, old), (new, prior) = [(dest, src) for dest, src, _, _ in choices]
        require(old == entry and prior == head and new == step and len({entry, head, step}) == 3, text)
    # A gap remains outside the interval. The descending series reaches the uint maximum.
    text = invariant('ranges')
    pairs = re.findall(r'\(or \(= (v_[0-9_]+) (v_[0-9_]+)\)', text)
    require(len(pairs) == 4 and all(dst != src for dst, src in pairs), text)
    for dst, src in pairs:
        start = f'(or (= {dst} {src}) '
        dense = f'(= {dst} #x{9:016x}) (and (bvule #x{0:016x} {dst}) (bvule {dst} #x{2:016x}))'
        odd = (f'(and (bvule #x{top-8:016x} {dst}) (bvule {dst} #x{top:016x}) '
               f'(= (bvand {dst} #x{1:016x}) #x{1:016x}))')
        require(start + dense + ')' in text or start + odd + ')' in text, text)
    require(text.count('(bvand ') == 2, text)
    # An inner visit either leaves both locals alone or changes both.
    incoming = r'\(or \(and \(= (v_[0-9_]+) (v_[0-9_]+)\) \(= (v_[0-9_]+) (v_[0-9_]+)\)\)'
    one = r' \(and \(= \1 #x0{15}1\) \(= \3 #x0{15}1\)\)'
    # In the second arm x copies y before y changes. The two stores appear in reverse order.
    two = (r' \(and \(= \1 #x0{15}1\) \(= \3 #x0{15}2\)\)'
           r' \(and \(= \3 #x0{15}3\) \(= \1 #x0{15}2\)\)')
    for name, arms in [('paired', one), ('lastpair', two)]:
        text = invariant(name)
        pairs = re.findall(incoming + arms + r'\)', text)
        require(len(pairs) == 2, text)
        first, last = pairs
        require(last[1::2] == first[::2] and len(set(first + last)) == 6, text)
    # Adjacent entries in the literal list can come from different branches.
    for name in ('separate', 'interrupted'):
        text = invariant(name)
        require(not re.search(incoming, text) and text.count('(or (= ') == 4, text)
    # An input assignment rules out a finite set even if a literal appears first.
    text = invariant('mixed')
    require('(or (= ' not in text, text)
    # The step assumes equality before both increments and tests the new pair.
    text = invariant('counter')
    entry, step = text.split('(and ')[1:]
    changes = re.findall(r'\(= (v_[0-9_]+) \(bvadd (v_[0-9_]+) #x0{15}1\)\)', step)
    (x1, x0), (i1, i0) = changes
    require(f'(= {x0} {i0})' in step and f'(not (= {x1} {i1}))' in step, text)
    require(x0 not in entry and i0 not in entry, text)
    require('(assert (or' not in invariant('stop'))
    # Each arm tests its final y twice, with the current binding and then its successor.
    for name in ('filtered', 'values', 'last', 'elements', 'bound'):
        text = invariant(name)
        tests = re.findall(r'\(not \(or \(= (v_[0-9_]+) #x0{16}\) \(= (v_[0-9_]+) #x0{16}\)\)\)', text)
        require(len(tests) == 5, text)
        (initial, entry), *steps = tests
        ends = {y for y, _ in steps}
        require(len(ends) == 2 and initial not in ends, text)
        arms = [{i for y, i in steps if y == end} for end in ends]
        require(all(len(arm) == 2 for arm in arms) and len(set.union(*arms)) == 3, text)
        current, = set.intersection(*arms)
        require(entry not in set.union(*arms) and f'(= {current} #x{0:016x})' in text, text)
        for successor in set.union(*arms) - {current}:
            if name == 'last':
                require(f'(= {successor} (bvadd {current} #x{1:016x}))' in text, text)
            elif name in ('filtered', 'values'):
                require(f'(bvult {successor} #x{3:016x})' in text, text)
            else:
                require(text.count(successor + ' ') == 2, text)

    export = make('verify-export', 'main() uint ens ret == 1: 1\n')

    def output_error(*args, code, path='', as_json=True):
        result = subprocess.run(
            [qq, 'verify', *args], cwd=export, env=settings,
            capture_output=True, text=True, timeout=25,
        )
        require(result.returncode == code, result)
        if as_json:
            data = json.loads(result.stdout)
            require(not result.stderr and data['ok'] is False, result)
            errors = data['errors']
            require(len(errors) == 1 and errors[0]['code'] == 'E001', data)
            message = errors[0]['msg']
        else:
            require(not result.stdout and result.stderr, result)
            message = result.stderr
        expected = 'missing value for --smt-dir' if code == 2 else 'could not write SMT goal'
        require(expected in message and path in message, result)

    for opts in [('--smt-dir', '--json'), ('--json', '--smt-dir', ''), ('--json', '--smt-dir')]:
        output_error(*opts, code=2)
    require(not (export / '--json').exists())
    value = run(export, '--json', code=0)
    valid = export / 'valid goals'
    valid.mkdir()
    require(run(export, '--json', '--smt-dir', valid.name, code=0) == value)
    goals = list(valid.glob('*.smt2'))
    require(len(goals) == 1 and goals[0].stat().st_size > 0, goals)

    blocked = export / 'blocked'
    blocked.write_text('keep this file', encoding='utf-8')
    output_error('--json', '--smt-dir', blocked.name, code=1, path=blocked.name)
    require(blocked.read_text(encoding='utf-8') == 'keep this file')
    missing = 'absent/child'
    output_error('--smt-dir', missing, code=1, path=missing, as_json=False)
    require(not (export / 'absent').exists())
    occupied = export / 'occupied'
    occupied.mkdir()
    (occupied / goals[0].name).mkdir()
    output_error('--json', '--smt-dir', occupied.name, code=1, path=goals[0].name)
    require((occupied / goals[0].name).is_dir())


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda p: Path(p).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-verify-roots-') as tmp:
        root = Path(tmp).resolve()
        check(args.qq, args.std, root)
        policy = root / 'safety-policy'
        policy.mkdir()
        test_safety_policy.fixtures(policy)
        test_safety_policy.check(args.qq, args.std, policy, baseline=False)
    print('Root verification reports preserve global results, certificates and SMT goals')
    print('Safety policy checks passed')
