#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Compare proof snapshots across source edits, scope changes and project moves."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


ROOT = Path(__file__).resolve().parents[1]


def require(ok, detail):
    if not ok:
        raise AssertionError(detail)


def check(qq, work):
    settings = dict(os.environ, QQ_STD=str(Path(os.environ.get('QQ_STD') or ROOT / 'std').resolve()))
    project = work / 'first'

    def run(*args, code=0, cmd='verify'):
        proc = subprocess.run([qq, cmd, *args], cwd=project, env=settings, capture_output=True, timeout=30)
        require(proc.returncode == code and not proc.stderr, (args, proc))
        return proc.stdout

    def write(body, padding=''):
        (project / 'src/main.qq').write_text(
            'import other\n' + padding + body + '\nextern input() uint\n'
            'main() uint uses mem: score(input()) + other.score()\n', encoding='utf-8')

    (project / 'src').mkdir(parents=True)
    (project / 'qq.toml').write_text('name="scores"\nentry="src/main.qq"\n', encoding='utf-8')
    (project / 'src/other.qq').write_text(
        'score() uint ens ret>0: 0\nextern from_c(n uint) uint req n>0 ens ret>=n\n', encoding='utf-8')
    before = 'score(x uint) uint ens ret==x ens ret>0: x'
    write(before)
    raw = run('--snapshot')
    expected = dict(format='qq-verify-1', groups=[
        dict(file='src/main.qq', fn='score', kind='ens', proved=1, statuses=['proved', 'unknown']),
        dict(file='src/other.qq', fn='from_c', kind='ffi_axiom', proved=0, statuses=['assumed', 'assumed']),
        dict(file='src/other.qq', fn='score', kind='ens', proved=0, statuses=['disproved']),
    ])
    require(json.loads(raw) == expected, raw)
    baseline = work / 'proofs.json'
    baseline.write_bytes(raw)
    # A full report still fails on the existing disproof. Snapshot and comparison are separate modes.
    report = json.loads(run('--json', code=1))
    require(report['disproved'] == 1 and report['unknown'] == 1, report)
    project = project.rename(work / 'moved project')
    write(before, '\n// A new source location\n\n')
    for args, cmd in [(('--json', 'src/./main.qq'), 'verify'), (('--', project / 'src/main.qq'), 'v')]:
        moved = run('--snapshot', *args, cmd=cmd)
        require(moved == raw, moved)
    (project / '-h').write_bytes(raw)
    (project / 'goals').mkdir()
    for cmd in ('verify', 'v'):
        help_text = run('--help', cmd=cmd)
        require(b'--snapshot' in help_text and b'--baseline' in help_text, help_text)
        require(run('--baseline', '-h', '--help', cmd=cmd) == help_text, cmd)
        match = run('--baseline', '-h', '--json', cmd=cmd)
        require(json.loads(match) == dict(ok=True, regressions=[]), match)
        for suffix in [('--help',), ('-b', '--help')]:
            invalid = json.loads(run('--json', '--baseline', *suffix, cmd=cmd, code=2))
            require(invalid.get('ok') is False, invalid)
        for option, flags in [
            ('--brief', ('--snapshot', '-b')), ('--brief', ('--brief', '--baseline', baseline)),
            ('--smt-dir', ('--smt-dir', 'goals', '--snapshot')), ('--smt-dir', ('--baseline', baseline, '--smt-dir', 'goals')),
        ]:
            invalid = json.loads(run(*flags, '--json', cmd=cmd, code=2))
            error, = invalid['errors']
            require(invalid.get('ok') is False and error['code'] == 'E001' and option in error['msg'], invalid)
    require(not any((project / 'goals').iterdir()), 'unexpected SMT output')
    scoped = json.loads(run('--snapshot', '--root-only'))
    require(scoped == dict(expected, groups=expected['groups'][:1]), scoped)
    same = json.loads(run('--baseline', baseline, '--json'))
    require(same == dict(ok=True, regressions=[]), same)

    # A new group on either side of the baseline and a new disproof inside it.
    baseline.write_bytes(run('--snapshot', '--root-only'))
    write('alpha() uint ens ret>0: 0\nscore(x uint) uint ens ret==x ens ret>0 ens ret!=x: x\nzulu() uint ens ret>0: 0')
    diff = ('--baseline', baseline, '--root-only')
    lost = [dict(file='src/main.qq', fn=name, kind='ens', proved_before=n, proved_after=n,
                 disproved_before=0, disproved_after=1) for name, n in [('alpha', 0), ('score', 1), ('zulu', 0)]]
    result = json.loads(run(*diff, '--json', code=1))
    require(result == dict(ok=False, regressions=lost), result)
    text = run(*diff, code=1)
    require(text.count(b'disproved 0 -> 1') == 3, text)

    # An insertion can shift a remaining disproof past an improved one.
    write('score(x uint) uint ens ret==x ens ret!=x ens ret!=x: x')
    baseline.write_bytes(run('--snapshot', '--root-only'))
    for conditions in ('==x ==x ==x !=x', '==x !=x ==x ==x'):
        write('score(x uint) uint ens ret' + ' ens ret'.join(conditions.split()) + ': x')
        require(json.loads(run(*diff, '--json')) == same, conditions)
    write('score(x uint) uint ens ret!=x ens ret==x ens ret==x ens ret==x: x')
    result = json.loads(run(*diff, '--json', code=1))
    order = dict(lost[1], proved_after=3, disproved_before=2, reason='obligation_order')
    require(result == dict(ok=False, regressions=[order]), result)
    baseline.write_bytes(raw)

    # Swap statuses within one kind so the proved count alone cannot find the loss.
    for body, ordinal, old, new in (
        ('score(x uint) uint ens ret>0 ens ret==x: x', 0, 'proved', 'unknown'),
        ('score(x uint) uint ens ret==x ens ret!=x: x', 1, 'unknown', 'disproved'),
        ('score(x uint) uint ens ret!=x ens ret==x: x', 0, 'proved', 'disproved'),
    ):
        write(body)
        result = json.loads(run('--json', '--baseline', baseline, code=1))
        want = {'file': 'src/main.qq', 'fn': 'score', 'kind': 'ens', 'ordinal': ordinal, 'from': old, 'to': new}
        require(result == dict(ok=False, regressions=[want]), result)
    text = run('--baseline', baseline, code=1)
    require(b'score' in text and b'src/main.qq' in text, text)
    write('score(x uint) uint ens ret==x ens ret>=0: x')
    improved = json.loads(run('--baseline', baseline, '--json'))
    require(improved == same and baseline.read_bytes() == raw, improved)

    # An extra condition can shift every ordinal. Count losses only when a shift cannot explain them.
    write('score(x uint) uint ens ret>0 ens ret==x ens ret>0: x')
    require(json.loads(run('--baseline', baseline, '--json')) == same, 'insertion')
    write('score(x uint) uint ens ret>0 ens ret>1 ens ret>2: x')
    change = json.loads(run('--baseline', baseline, '--json', code=1))
    expected_loss = dict(file='src/main.qq', fn='score', kind='ens', proved_before=1, proved_after=0,
                         disproved_before=0, disproved_after=0)
    require(change == dict(ok=False, regressions=[expected_loss]), change)

    # Moving the only proof to the end cannot be explained by an insertion.
    write('score(x uint) uint ens ret>0 ens ret>1 ens ret==x: x')
    ordered = dict(expected_loss, proved_after=1, reason='obligation_order')
    result = json.loads(run('--baseline', baseline, '--json', code=1))
    require(result == dict(ok=False, regressions=[ordered]), result)
    require(b'no order-preserving match' in run('--baseline', baseline, code=1), result)

    # On removal a compatible suffix is enough, even if the first ordinal changed.
    write('score(x uint) uint ens ret>0 ens ret==x ens ret>=0: x')
    baseline.write_bytes(run('--snapshot'))
    write('score(x uint) uint ens ret>1 ens ret==x: x')
    require(json.loads(run('--baseline', baseline, '--json')) == same, 'removal')
    write(before)
    result = json.loads(run('--baseline', baseline, '--json', code=1))
    require(result == dict(ok=False, regressions=[dict(ordered, proved_before=2)]), result)
    baseline.write_bytes(raw)

    for flags in (('--snapshot', '--baseline', baseline), ('--baseline', baseline, '--baseline', baseline),
                  ('--baseline',), ('--snapshot', '--snapshot'), ('--baseline', '--snapshot')):
        invalid = json.loads(run(*flags, '--json', code=2))
        require(invalid.get('ok') is False, (flags, invalid))
    def usage(path, message, *args, cmd='verify'):
        invalid = json.loads(run('--baseline', path, '--json', *args, cmd=cmd, code=2))
        require(invalid.get('ok') is False and 'regressions' not in invalid, invalid)
        error, = invalid['errors']
        require((error['code'], error['file'], error['line'], error['col'], error['msg']) ==
                ('E001', '<input>', 1, 1, 'qq verify: ' + message), invalid)

    usage(work / 'absent', 'cannot read baseline', '--timings', cmd='v')
    for malformed in [dict(expected, groups=[{}]), dict(expected, groups=[dict(expected['groups'][0], proved=2)])]:
        baseline.write_text(json.dumps(malformed), encoding='utf-8')
        usage(baseline, 'invalid baseline snapshot')

    # Test titles can be empty or share a name with a function. Lambda IDs change with the module.
    source = ('test "": assert(true)\ntest "score": assert(true)\n'
              'score() uint { assert(true); 1 }\nmain() uint:\n f fn(uint) uint=|x uint| 10/(x+1)\n f(2)+score()\n')
    entry = project / 'src/main.qq'
    entry.write_text(source, encoding='utf-8')
    all_sites = run('--snapshot')
    baseline.write_bytes(all_sites)
    entries = [g['fn'] for g in json.loads(all_sites)['groups']]
    require(entries == ['main.<lambda#0>', 'score', 'test ""', 'test "score"'], entries)
    entry.write_text('idle() uint: 0\n' + source, encoding='utf-8')
    require(run('--snapshot') == all_sites, 'unrelated declaration changed lambda identity')
    require(json.loads(run('--baseline', baseline, '--json')) == same, 'generated baseline did not match')
    without_tests = json.loads(run('--snapshot', '--no-tests'))
    require([g['fn'] for g in without_tests['groups']] == entries[:2], without_tests)
    repeated = 'test "same":\n f fn(uint) uint=|x uint| 10/(x+1)\n assert(f(1)==5)\n'
    entry.write_text(repeated * 2 + 'main() uint: 0\n', encoding='utf-8')
    names = [g['fn'] for g in json.loads(run('--snapshot'))['groups']]
    require(len(set(names)) == 4, names)
    require(not json.loads(run('--snapshot', '--no-tests'))['groups'], names)
    # A hidden test can instantiate a generic function with a distinct move closure.
    from_test = 'test "same":\n x=1\n assert(box(move |v uint| {v+x},1)==21)\n'
    entry.write_text('box<F>(f F,n uint) uint uses alloc: f(20/n)\n' + from_test * 2 + 'main() uint: 0\n',
                     encoding='utf-8')
    owners = {g['fn'] for g in json.loads(run('--snapshot'))['groups'] if g['kind'] == 'div'}
    filtered = json.loads(run('--snapshot', '--no-tests'))['groups']
    require(len(owners) == 2 and {g['fn'] for g in filtered} == owners, filtered)
    # Keep each instance paired with its own body even when their creation order reverses.
    generic = 'read<T>(x T) uint:\n f=|n uint| 10/(sizeof(T)-1)\n f(1)\nmain() uint: '
    entry.write_text(generic + 'read(1)+read(2 as byte)\n', encoding='utf-8')
    instances = run('--snapshot')
    require(len(json.loads(instances)['groups']) == 2, instances)
    baseline.write_bytes(instances)
    entry.write_text(generic + 'read(2 as byte)+read(1)\n', encoding='utf-8')
    require(run('--snapshot') == instances, 'generic call order changed a snapshot')
    require(json.loads(run('--baseline', baseline, '--json')) == same, 'generic call order changed a baseline')
    # Each specialization reaches a different lambda in the same declaration.
    branch = ('read<T>(x T) uint:\n if T.size==1:\n  f=|n uint| 10/sizeof(T)\n  return f(1)\n'
              ' else:\n  g=|n uint| 20/sizeof(T)\n  return g(1)\nmain() uint: ')
    entry.write_text(branch + 'read(1)+read(2 as byte)\n', encoding='utf-8')
    sites = run('--snapshot')
    baseline.write_bytes(sites)
    swapped = branch + 'read(2 as byte)+read(1)\n'
    entry.write_text(swapped, encoding='utf-8')
    require(run('--snapshot') == sites, 'generic branch order changed lambda identity')
    entry.write_text(swapped.replace('10/sizeof(T)', '10/(sizeof(T)-1)'), encoding='utf-8')
    lost = json.loads(run('--baseline', baseline, '--json', code=1))['regressions']
    require(len(lost) == 1 and lost[0]['kind'] == 'div' and lost[0]['fn'] == 'read.<lambda#0>$u8', lost)
    # A display name can refer to two unrelated argument types.
    for module, ty in (('a', 'byte'), ('b', 'uint')):
        (entry.parent / f'{module}.qq').write_text(f'struct Row: n {ty}\n', encoding='utf-8')
    row = 'import a\nimport b\nread<T>(x T) uint: 10/(sizeof(T)-1)\nmain() uint: '
    entry.write_text(row + 'read(a.Row{1})+read(b.Row{1})\n', encoding='utf-8')
    separate = run('--snapshot')
    groups = json.loads(separate)['groups']
    require(len({g['fn'] for g in groups}) == 2, groups)
    baseline.write_bytes(separate)
    entry.write_text(row + 'read(b.Row{1})+read(a.Row{1})\n', encoding='utf-8')
    require(run('--snapshot') == separate, 'types from different modules shared an ordinal')
    require(json.loads(run('--baseline', baseline, '--json')) == same, 'swapped type order changed baseline')
    # Two move sites on one line and one generic site used with two different types.
    # The callback is also nested in a record argument to another generic function.
    closure = ('struct Box<F>: f F\n'
               'apply<T>(x T,n uint) uint uses alloc: x.f(10/n)\n'
               'box<F>(f F,n uint) uint uses alloc: apply(Box<F>{f},n)+f(20/n)\n'
               'via<T>(x T,n uint) uint uses alloc: box(move |v uint| {v+(x as uint)},n)\n'
               'main() uint uses alloc:\n x=2\n box(move |v uint| {v+x},1)+box(move |w uint| {w+x},1)+')
    entry.write_text(closure + 'via(1,1)+via(2 as byte,1)\n', encoding='utf-8')
    saved = run('--snapshot')
    names = {g['fn'] for g in json.loads(saved)['groups']}
    require(len(names) == 8, names)
    baseline.write_bytes(saved)
    shifted = '// A comment moves all three sites\n' + closure + 'via(2 as byte,1)+via(1,1)\n'
    entry.write_text(shifted, encoding='utf-8')
    require(run('--snapshot') == saved, 'move closure labels depended on line numbers or instantiation order')
    entry.write_text(shifted.replace('{v+x},1)', '{v+x},0)'), encoding='utf-8')
    lost = json.loads(run('--baseline', baseline, '--json', code=1))['regressions']
    require(len(lost) == 2 and all(r['fn'] in names and r['from'] == 'proved' for r in lost), lost)
    write('score(x uint) uint: missing')
    bad = json.loads(run('--snapshot', '--json', code=1))
    require(bad.get('ok') is False and 'groups' not in bad, bad)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='verify-snapshot-') as tmp:
        check(args.qq.resolve(), Path(tmp).resolve())
    print('Verification snapshots retain file, function, kind and ordinal across edits')
