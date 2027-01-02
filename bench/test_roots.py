#!/usr/bin/env python3
"""Check test selection, duplicate labels, file attribution and filtered dispatch."""
import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from direct_host import direct_runner
from seed_fixture import seed_copy
from test_invocation_errors import usage_error


def check(exe, cwd, cmd, args, expected, *, details=None):
    command = [str(exe), cmd, '--json', *args]
    result = subprocess.run(command, cwd=cwd, text=True, capture_output=True, timeout=45)
    summary = json.loads(result.stdout)
    cases = summary.get('cases', [])
    bad = sum(not row[2] for row in expected)
    visible = [row for row in expected if not row[2] or cmd == 'test']
    actual = [(row['file'], row['name'], row['ok']) for row in cases]
    counts = tuple(summary[key] for key in ('total', 'passed', 'failed'))
    mismatch = actual != visible or counts != (len(expected), len(expected)-bad, bad)
    if mismatch or result.returncode != int(bool(bad)):
        raise AssertionError((command, visible, result.returncode, result.stdout, result.stderr))
    if details and not all(details in row['detail'] for row in cases):
        raise AssertionError((command, details, cases))


def check_entry(exe, cwd):
    program = cwd/'entry.qq'
    out = cwd/'out.c'
    for text, error in [('main(n uint): n', 'E111'), ('struct Pair: x,y uint\nmain(): Pair{1,2}', 'E116')]:
        program.write_text(text + '\ntest "separate": assert(true)\n')
        subprocess.run([exe, 'test', '-t', 'interp', program.name], cwd=cwd, check=True, capture_output=True, timeout=5)
        for args in (['run', '-t', 'interp'], ['build', '-t', 'c11', '-o', out]):
            p = subprocess.run([exe, *args, program.name], cwd=cwd, text=True, capture_output=True, timeout=5)
            assert p.returncode == 1 and error in p.stderr and not out.exists(), p
    program.write_text('struct Pair: x,y uint\nmain(): _=Pair{1,2}\n')
    subprocess.run([exe, 'run', '-t', 'interp', program.name], cwd=cwd, check=True, capture_output=True, timeout=5)


def check_project(qq, qqc, project):
    src = project/'modules'
    (src/'deep').mkdir(parents=True)
    (project/'qq.toml').write_text('name = "sample"\nentry = "modules/app.qq"\nsrc = "modules"\n')
    (src/'app.qq').write_text('import dep\ntest "entry": assert(dep.value()==7)\n')
    (src/'dep.qq').write_text('value() uint: 7\ntest "imported": assert(value()==7)\n')
    (src/'deep'/'other.qq').write_text('test "sibling": assert(false)\n')
    (project/'outside.qq').write_text('test "outside": assert(false)\n')
    if os.name == 'posix':
        (src/'link.qq').symlink_to(project/'outside.qq')
        (src/'cycle').symlink_to(src, target_is_directory=True)
    args = ['-t', 'interp']
    for exe in (qq, qqc):
        root = str(src.resolve()) if exe == qqc else 'modules'
        names = [str(Path(root)/f) for f in ('app.qq', 'deep/other.qq', 'dep.qq')]
        cases = list(zip(names, ('entry', 'sibling', 'imported'), (True, False, True)))
        check(exe, project, 'test', args, cases)
        check(exe, project, 'test', [*args, '-k', 'imported'], cases[2:])
        check(exe, project, 'test', [*args, 'modules/app.qq'], [('modules/app.qq', 'entry', True)])
        check(exe, src/'deep', 'test', args, [(str((project/f).resolve()), n, ok) for f, n, ok in cases])
    check(qq, project, 'test', [*args, '--affected', 'dep.value'],
          [('modules/app.qq', 'entry', True), ('modules/dep.qq', 'imported', True)])
    (src/'app.qq').unlink()
    for exe in (qq, qqc):
        result = subprocess.run([exe, 'test', *args], cwd=project, text=True, capture_output=True, timeout=5)
        assert result.returncode == 2 and 'missing project entry' in result.stderr, result


def check_implicit_entry(qq, qqc, root):
    src = root/'src'
    src.mkdir(parents=True)
    manifest = root/'qq.toml'
    nested = src/'qq.toml'
    nested.write_text('name="member"\nentry="launch.qq"\n')
    (src/'main.qq').write_text('main() int: 31\n')
    (src/'launch.qq').write_text('main() int: 17\n')
    workspace = '[workspace]\nmembers=["src"]\n'
    out = root/'out.c'
    run_args = ['run', '-t', 'interp']

    def invoke(exe, cwd, *args, status):
        result = subprocess.run([exe, *args], cwd=cwd, text=True, capture_output=True, timeout=15)
        assert result.returncode == status, (exe, cwd, args, result)
        return result

    for exe in (qq, qqc):
        manifest.write_text(workspace)
        invoke(exe, src, *run_args, status=17)
        invoke(exe, root, *run_args, 'src/launch.qq', status=17)
        for args in (run_args, ['build', '-t', 'c11', '-o', out], ['check']):
            result = invoke(exe, root, *args, status=2)
            assert not result.stdout and 'project entry belongs to a nested package:' in result.stderr, result
            assert not out.exists(), result
        manifest.write_text('name="root"\nentry=""\n' + workspace)
        invoke(exe, root, *run_args, status=2)
        manifest.write_text('"entry"="src/launch.qq"\n' + workspace)
        invoke(exe, root, *run_args, status=17)
        manifest.write_text('entry="src/main.qq"\n' + workspace)
        invoke(exe, root, *run_args, status=31)

    nested.write_text('')
    (root/'other').mkdir()
    (root/'other/qq.toml').write_text('name="other"\n')
    manifest.write_text('name="root"\n[workspace]\nmembers=["other"]\n')
    for exe in (qq, qqc):
        invoke(exe, root, *run_args, status=31)


def check_nested_projects(qq, qqc, root):
    check_implicit_entry(qq, qqc, root/'implicit-entry')
    outer, fixture = root/'outer', root/'fixture'
    nested = outer/'src/nested'
    unlisted = outer/'src/unlisted'
    transparent = outer/'src/transparent'
    for project in (nested, unlisted, transparent, fixture):
        (project/'src').mkdir(parents=True)
    (root/'qq.toml').write_text(
        'name="top"\nentry="top.qq"\nsrc="outer/src/nested/src"\n'
        '[workspace]\nmembers=["outer","outer/src/nested"]\n'
    )
    (outer/'qq.toml').write_text('name="outer"\n')
    (nested/'qq.toml').write_text('name="nested"\n[dev-deps]\nfixture={path="../../../fixture"}\n')
    (fixture/'qq.toml').write_text('name="fixture"\n')
    (fixture/'src/lib.qq').write_text('value() int: 7\n')
    (unlisted/'qq.toml').write_text('name="unlisted"\n')
    (unlisted/'src/main.qq').write_text('test "unlisted": assert(false)\n')
    (transparent/'qq.toml').touch()
    (transparent/'src/main.qq').write_text('test "inherited": assert(true)\n')
    (root/'top.qq').write_text('marker() int: 1\ntest "root": assert(marker()==1)\n')
    (outer/'src/main.qq').write_text('test "outer": assert(true)\n')
    (nested/'src/main.qq').write_text(
        'import fixture\nmarker() int: 7\ntest "nested dev": assert(fixture.value()==marker())\n'
    )
    settings = dict(os.environ, QQ_HOME=str(root/'home'), QQ_CACHE=str(root/'cache'))
    subprocess.run([qq, 'sync', '--json'], cwd=outer, env=settings, check=True, capture_output=True, timeout=30)

    def selected(exe, cwd, *args):
        result = subprocess.run([exe, 'test', '--json', '--no-cache', '-t', 'interp', *args],
                                cwd=cwd, env=settings, capture_output=True, text=True, timeout=30)
        assert result.returncode == 0 and not result.stderr, result
        report = json.loads(result.stdout)
        assert report['total'] == report['passed'] == len(report['cases']), report
        return sorted(case['name'] for case in report['cases'])

    for exe in (qq, qqc):
        assert selected(exe, outer/'src') == ['inherited', 'outer']
        assert selected(exe, root) == ['root']
        assert selected(exe, nested/'src') == ['nested dev']
        assert selected(exe, outer/'src', 'nested/src') == ['nested dev']
    assert selected(qq, outer/'src', '--workspace') == ['inherited', 'nested dev', 'outer', 'root']
    assert selected(qq, nested/'src', '--workspace', '--affected', 'fixture.value') == ['nested dev']
    assert selected(qq, root, '--workspace', '--affected', 'top.marker') == ['root']
    fixture.rename(root/'fixture-offline')
    for exe in (qq, qqc):
        assert selected(exe, outer/'src', '--filter', 'outer') == ['outer']

    virtual = root/'virtual'
    (virtual/'src').mkdir(parents=True)
    (virtual/'qq.toml').write_text('[workspace]\nmembers=["src"]\n')
    (virtual/'src/qq.toml').write_text('name="leaf"\nentry="main.qq"\n')
    (virtual/'src/main.qq').write_text('test "virtual member": assert(true)\n')
    for exe in (qq, qqc):
        result = subprocess.run([exe, 'test', '--json', '-t', 'interp'], cwd=virtual,
                                env=settings, capture_output=True, text=True, timeout=30)
        if 'project entry belongs to a nested package' not in usage_error(result):
            raise AssertionError(result)
        assert selected(exe, virtual, 'src/main.qq') == ['virtual member']
    assert selected(qq, virtual, '--workspace') == ['virtual member']

    for entry in ('', 'entry=""\n'):
        (virtual/'qq.toml').write_text(f'name="top"\n{entry}[workspace]\nmembers=["src"]\n')
        assert selected(qq, virtual, '--workspace') == ['virtual member']

    (virtual/'root-tests').mkdir()
    (virtual/'root-tests/lib.qq').write_text('test "declared root": assert(true)\n')
    (virtual/'qq.toml').write_text('name="top"\nentry=""\nsrc="root-tests"\n[workspace]\nmembers=["src"]\n')
    assert selected(qq, virtual, '--workspace') == ['declared root', 'virtual member']
    (virtual/'qq.toml').write_text('"entry"="src/main.qq"\nsrc="root-tests"\n[workspace]\nmembers=["src"]\n')
    for exe in (qq, qqc):
        assert selected(exe, virtual) == ['declared root', 'virtual member']
    forward = seed_copy(root/'forward', qqc, forward_to=qq)
    for exe in (qq, forward):
        assert selected(exe, virtual/'src', '--workspace') == ['declared root', 'virtual member']

    (virtual/'src/qq.toml').write_text('')
    (virtual/'qq.toml').write_text('[workspace]\nmembers=["member"]\n')
    (virtual/'member').mkdir()
    (virtual/'member/qq.toml').write_text('name="leaf"\nentry="main.qq"\n')
    (virtual/'member/main.qq').write_text('test "other member": assert(true)\n')
    assert selected(qq, virtual, '--workspace') == ['other member', 'virtual member']


def run(qq, qqc, cwd, wasm):
    check_project(qq, qqc, cwd/'project')
    check_nested_projects(qq, qqc, cwd/'workspace')
    (cwd/'arg.qq').write_text('main() uses io: puts(arg(1))\n')
    for exe in (qq, qqc):
        empty = cwd/'empty-dir'
        empty.mkdir(exist_ok=True)
        for args in ([], ['--json'], ['--json', '']):
            p = subprocess.run([exe, 'init', *args], cwd=empty, text=True, capture_output=True, timeout=5)
            assert p.returncode == 2 and not list(empty.iterdir()), p
            if args:
                assert not p.stderr and json.loads(p.stdout)['ok'] is False, p
        check_entry(exe, cwd)
        for args, code, output in [(['--json', 'arg.qq'], 2, ''), (['arg.qq', '--', '--json'], 0, '--json')]:
            p = subprocess.run([exe, 'run', '-t', 'interp', *args], cwd=cwd, text=True, capture_output=True, timeout=5)
            assert p.returncode == code and p.stdout.strip() == output, p
    (cwd/'other').mkdir()
    (cwd/'dep.qq').write_text('value() uint: 7\ntest "same": assert(false)\ntest "imported only": assert(false)\n')
    (cwd/'root.qq').write_text('import dep\ntest "same": assert(dep.value()==7)\ntest "same": assert(true)\n')
    (cwd/'other/root.qq').write_text('test "same": assert(true)\n')
    (cwd/'baddep.qq').write_text('test "type error": missing_name()\n')
    (cwd/'bad.qq').write_text('import baddep\ntest "selected": assert(true)\n')
    (cwd/'empty.qq').write_text('import dep\nf() uint: dep.value()\n')
    (cwd/'dispatch.qq').write_text('import dep\ntest "--allow-empty": assert(false)\ntest "selected": assert(dep.value()==7)\n')
    (cwd/'filtered.qq').write_text('extern unused_unresolved() uint\ntest "excluded": assert(unused_unresolved()==1)\ntest "selected": assert(true)\n')
    (cwd/'native.qq').write_text('''import std/sync
_worker(x uint): _=x
test "worker":
 use t=sync.spawn(_worker,0)?
 _=t.join()
test "selected": assert(true)
''')
    paths = ['root.qq', 'other/root.qq', './root.qq', 'root.qq', str(cwd/'root.qq')]
    selected = [('root.qq', 'same', True)]*2 + [('other/root.qq', 'same', True)]
    imported = [('dep.qq', name, False) for name in ('same', 'imported only')]
    dispatch = [('dispatch.qq', 'selected', True)]
    for exe, rust, flags in ((qqc, True, []), (qq, False, ['-t', 'interp'])):
        error = '<compile>' if rust else '<check>'
        for key in ('selected', 'no match'):
            check(exe, cwd, 'test', [*flags, '-k', key, 'bad.qq'], [('bad.qq', error, False)])
        check(exe, cwd, 'test', [*flags, *paths], selected)
        check(exe, cwd, 'test', [*flags, 'empty.qq'], [])
        check(exe, cwd, 'test', [*flags, '-k', 'imported', 'root.qq'], [])
        check(exe, cwd, 'test', [*flags, '--allow-empty', '-k', 'imported', 'root.qq'], [])
        check(exe, cwd, 'test', [*flags, '-k', 'same', 'dep.qq', '--allow-empty'], imported[:1])
        check(exe, cwd, 'test', [*flags, *paths, 'dep.qq'], selected + imported)
        for flag in ('-k', '--filter'):
            check(exe, cwd, 'test', [*flags, flag, 'lect', 'dispatch.qq'], dispatch)
            check(exe, cwd, 'test', [*flags, flag, '--allow-empty', 'dispatch.qq'], [('dispatch.qq', '--allow-empty', False)])
            p = subprocess.run([exe, 'test', flag], cwd=cwd, capture_output=True, text=True, timeout=5)
            assert p.returncode == 2 and not p.stdout and f'missing value for {flag}' in p.stderr, p
    direct = [t for t in ('aarch64', 'aarch64-linux', 'x86_64-linux') if direct_runner(t, cwd) == ()]
    for target in direct + ['native'] + (['wasm', 'web'] if wasm else []):
        check(qq, cwd, 'test', ['-t', target, '-k', 'selected', 'dispatch.qq'], dispatch)
        check(qq, cwd, 'test', ['-t', target, '--diff', '-k', 'selected', 'filtered.qq'], [('filtered.qq', 'selected', True)])
    check(qqc, cwd, 'test', ['--diff', '-k', 'selected', 'dispatch.qq'], dispatch, details='2/2 match')
    check(qqc, cwd, 'test', ['--diff', '-k', 'selected', 'filtered.qq'], [('filtered.qq', 'selected', True)], details='2/2 match')
    check(qqc, cwd, 'test', ['-k', 'selected', 'native.qq'], [('native.qq', 'selected', True)], details='steps')
    for target, detail in (('native', 'ok (c11)'), ('interp', 'steps')):
        check(qqc, cwd, 'test', ['-t', target, '-k', 'selected', 'dispatch.qq'], dispatch, details=detail)
        check(qqc, cwd, 'test', ['--target', target, '--diff', '-k', 'selected', 'filtered.qq'], [('filtered.qq', 'selected', True)], details='2/2 match')
    # One worker must not change how the other test is selected or executed.
    def mixed(*args, fmt='--json'):
        p = subprocess.run([qqc, 'test', fmt, *args, 'native.qq'], cwd=cwd, check=True, capture_output=True, text=True, timeout=45)
        if fmt == '--jsonl':
            return list(map(json.loads, p.stdout.splitlines()))
        return json.loads(p.stdout)
    summary = mixed('-t', 'interp')
    worker, basic = summary.pop('cases')
    assert worker.get('skipped') and not worker['ok'] and worker['name'] == 'worker' and 'steps' in basic['detail'], (worker, basic)
    assert summary == dict(total=2, passed=1, failed=0, skipped=1), summary
    assert mixed('-t', 'interp', '--fail-only') == summary
    legacy, _, last = mixed('-t', 'interp', fmt='--jsonl')
    assert legacy['test'] == 'worker' and legacy['ok'] and legacy['skipped'] and last == dict(summary, summary=True)
    summary = mixed('--diff')
    worker, basic = summary.pop('cases')
    assert worker['detail'] == '1/1 match' and basic['detail'] == '2/2 match', (worker, basic)
    assert summary == dict(total=2, passed=2, failed=0), summary
    for flags, why in ((['--json', '--jsonl'], 'choose either'), (['-t'], 'missing value'), (['--target', 'missing'], 'unknown target')):
        p = subprocess.run([qqc, 'test', *flags], cwd=cwd, capture_output=True, text=True, timeout=5)
        if '--json' in flags:
            if why not in usage_error(p):
                raise AssertionError(p)
        elif p.returncode != 2 or p.stdout or why not in p.stderr:
            raise AssertionError(p)
    for cmd in ('t', 'd'):
        check(qq, cwd, cmd, ['-k', 'selected', 'dispatch.qq'], dispatch)
        check(qq, cwd, cmd, ['-k', 'same', 'root.qq', 'dep.qq'], selected[:2] + imported[:1])

    # An invalid link declaration fails the whole driver. Only the second file has a selected test.
    other = cwd/'other'
    (other/'qq.toml').write_text('name="other"\n[link]\nlibs=[""]\n')
    (other/'chosen.qq').write_text('test "chosen": assert(true)\n')
    for exe in (qq, qqc):
        check(exe, other, 'test', ['-t', 'native', '-k', 'chosen', 'root.qq', 'chosen.qq'],
              [('chosen.qq', '<link>', False)])

    (cwd/'qq.toml').write_text('name = "testroots"\nversion = "0.1.0"\nentry = "root.qq"\n')
    for exe, rust, flags in ((qqc, True, []), (qq, False, ['-t', 'interp'])):
        entry = str((cwd/'root.qq').resolve()) if rust else 'root.qq'
        check(exe, cwd, 'test', flags, [(entry, 'same', True)]*2)

    # Failing tests report assert location and error tag names in interp (human + --json) and compiled tests.
    (cwd/'diag_fail.qq').write_text(
        'import std/str\n'
        'test "assert fail":\n'
        ' x = 2 + 2\n'
        ' assert(x == 5)\n'
        'test "try error fail":\n'
        ' _ = str.parse_u64("nope")?\n'
        'test "try none fail":\n'
        ' a = str.index_of_byte("abc", 122)?\n'
        ' assert(a == 0)\n'
        'test "typed error": fail tag(uint(23))\n'
    )

    def failing(target, *flags):
        cmd = [qq, 'test', '-t', target, *flags, 'diag_fail.qq']
        result = subprocess.run(cmd, cwd=cwd, capture_output=True, text=True, timeout=30)
        if result.returncode != 1:
            raise AssertionError(result)
        return result

    details = [
        'assert failed at diag_fail.qq:4',
        'err=badint at diag_fail.qq:6',
        'err=none at diag_fail.qq:8',
        'err=tag at diag_fail.qq:10',
    ]
    human = failing('interp')
    for detail in details:
        if f'[{detail}]' not in human.stdout:
            raise AssertionError((detail, human))
    cases = json.loads(failing('interp', '--json').stdout)['cases']
    if [c.get('detail') for c in cases] != details:
        raise AssertionError(cases)
    expected = [(c['name'], False) for c in cases]
    compiled = ('aarch64', 'aarch64-linux', 'x86_64-linux', 'riscv64-linux', 'x86_64-windows')
    for target in ['native'] + [t for t in compiled if direct_runner(t, cwd, test_driver=True) is not None]:
        flags = [] if target == 'native' else ['--verify-output']
        result = failing(target, '--json', *flags)
        report = json.loads(result.stdout)
        if flags and (report.get('backend_verified') is not True or report.get('verified_drivers') != 1):
            raise AssertionError(result)
        if [(c['name'], c['ok']) for c in report['cases']] != expected:
            raise AssertionError(result)
        diagnostics = [line for line in result.stderr.splitlines() if line.startswith('qq error')]
        if diagnostics != ['qq error: badint', 'qq error: none', 'qq error: tag']:
            raise AssertionError((target, diagnostics, result.stderr))


if __name__ == '__main__':
    args = argparse.ArgumentParser(description=__doc__)
    args.add_argument('--qq', type=Path, default=Path('bin/qq'))
    args.add_argument('--stage0', type=Path, default=Path('target/release/qqc'))
    args.add_argument('--wasm', action='store_true', help='include the wasm32 and web runners under Node.js')
    opts = args.parse_args()
    os.environ['QQ_STD'] = str(Path(os.getenv('QQ_STD','std')).resolve())
    with tempfile.TemporaryDirectory(prefix='qq_test_roots_') as td:
        run(opts.qq.resolve(), opts.stage0.resolve(), Path(td), opts.wasm)
    print('Test selection checks passed')
