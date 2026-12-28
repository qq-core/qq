#!/usr/bin/env python3
"""Check test coverage, filtering, workspace source identity and report publication."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


if not __debug__:
    raise SystemExit("coverage checks require Python assertions")


ENTRIES = """\
import std/io
import std/os

first() int: 7
second() int: 11
unused() int: 13

test "first case":
 io.println("coverage fixture output")
 assert(first()==7)

test "second case": assert(second()==11)
"""

FAIL_AND_EXIT = """
test "ordinary failure":
 assert(first()==7)
 fail expected

test "early exit":
 assert(first()==7)
 os.exit(0)

test "aborted":
 assert(first()==7)
 trap()
"""

ERRORS = """\
choose(mode int) int!offline|denied:
 if mode==1: fail offline
 if mode==2: fail denied
 17

forward(mode int) int!offline|denied:
 choose(mode)?

recover(mode int) int!denied:
 forward(mode) catch {offline: 19}?

test "recovered": assert(recover(1)?==19)
test "denied":
 got=recover(2) catch {denied: 23}
 assert(got==23)
"""

ENTRIES_SOURCE = 'entries.qq'
ERRORS_SOURCE = 'errors.qq'
LCOV = 'coverage output.info'
PASS_CASES = [('first case', True), ('second case', True)]


def run(compiler, root, sdk, *args, source=ENTRIES_SOURCE, command='test'):
    return subprocess.run(
        [compiler, command, '--json', source, *args],
        cwd=root, env=dict(os.environ, QQ_STD=str(sdk)), capture_output=True, text=True, timeout=45,
    )


def case_report(result, *, code, total, failed, cases=None):
    assert result.returncode == code, result
    report = json.loads(result.stdout)
    assert (report['total'], report['passed'], report['failed']) == (total, total - failed, failed), result
    if cases is not None:
        assert [(case['name'], case['ok']) for case in report.get('cases', [])] == cases, result
    return report


def coverage_report(result, *, code=0, selected, failed=0, complete=True, cases=None, target='native'):
    coverage = case_report(result, code=code, total=selected, failed=failed, cases=cases)['coverage']
    assert coverage['target'] == target and coverage['complete'] is complete, coverage
    assert coverage['selected_tests'] == selected, coverage
    return coverage


def kind_counts(coverage, kind):
    data = coverage['by_kind'][kind]
    assert 'percent' in data, coverage
    return data['hit'], data['total']


def points(coverage, source):
    sites = coverage['uncovered']
    assert all(Path(site['file']).name == source and site['line'] > 0 and site['column'] > 0 for site in sites), sites
    return {(site['kind'], site['function'], site['line'], site['error']) for site in sites}


def check_lcov(text):
    lines = text.splitlines()
    sources = [line[3:] for line in lines if line.startswith('SF:')]
    assert [Path(path).name for path in sources] == [ENTRIES_SOURCE], text
    assert lines.count('end_of_record') == 1, text
    declarations = dict(line[3:].split(',', 1) for line in lines if line.startswith('FN:'))
    assert declarations == {'4': 'first', '5': 'second', '6': 'unused'}, text
    functions = {name: int(hit) for hit, name in (line[5:].split(',', 1) for line in lines if line.startswith('FNDA:'))}
    assert set(functions) == {'first', 'second', 'unused'}, text
    assert functions['first'] > 0 and functions['second'] > 0 and functions['unused'] == 0, text
    data = {int(line): int(hit) for line, hit, *_ in (line[3:].split(',') for line in lines if line.startswith('DA:'))}
    assert set(data) == {4, 5, 6} and data[4] > 0 and data[5] > 0 and data[6] == 0, text


def check_entries(invoke, root):
    artifact = root / LCOV
    result = invoke('--coverage', '--min-coverage', '66', '--lcov', LCOV)
    base = coverage_report(result, selected=2, cases=PASS_CASES)
    assert 'coverage fixture output' in result.stderr, result
    assert (base['hit'], base['total'], base['minimum'], base['minimum_met']) == (4, 6, 66, True), base
    assert 66 <= base['percent'] < 67, base
    assert kind_counts(base, 'function') == (2, 3) and kind_counts(base, 'error') == (0, 0), base
    assert {(kind, fn, line) for kind, fn, line, _ in points(base, ENTRIES_SOURCE)} == {
        ('function', 'unused', 6), ('statement', 'unused', 6),
    }, base
    text = artifact.read_text(encoding='utf-8')
    check_lcov(text)

    explicit = invoke('--coverage', '-t', 'native', '--min-coverage=66', f'--lcov={LCOV}', '--fail-only')
    assert coverage_report(explicit, selected=2, cases=[]) == base, explicit
    assert artifact.read_text(encoding='utf-8') == text
    ordinary = case_report(invoke('-t', 'native'), code=0, total=2, failed=0, cases=PASS_CASES)
    assert 'coverage' not in ordinary, ordinary

    artifact.unlink()
    high = coverage_report(invoke('--coverage', '--min-coverage=67', f'--lcov={LCOV}'), code=1, selected=2, cases=PASS_CASES)
    assert (high['hit'], high['total'], high['minimum'], high['minimum_met']) == (4, 6, 67, False), high
    assert artifact.read_text(encoding='utf-8') == text

    filtered = coverage_report(invoke('--coverage', '-k', 'second'), selected=1, cases=PASS_CASES[1:])
    assert (filtered['hit'], filtered['total']) == (2, 6), filtered
    assert {(kind, fn, line) for kind, fn, line, _ in points(filtered, ENTRIES_SOURCE)} == {
        ('function', 'first', 4), ('function', 'unused', 6),
        ('statement', 'first', 4), ('statement', 'unused', 6),
    }, filtered

    empty = coverage_report(
        invoke('--coverage', '-k', 'nothing matches', '--min-coverage=0', f'--lcov={LCOV}'),
        code=1, selected=0, complete=False, cases=[],
    )
    assert empty['minimum_met'] is None, empty
    assert artifact.read_text(encoding='utf-8') == text


def check_failures(invoke, root):
    (root / ENTRIES_SOURCE).write_text(ENTRIES + FAIL_AND_EXIT, encoding='utf-8')
    artifact = root / LCOV
    failed = coverage_report(
        invoke('--coverage', '-k', 'ordinary failure', '--min-coverage=1', f'--lcov={LCOV}'),
        code=1, selected=1, failed=1, cases=[('ordinary failure', False)],
    )
    assert (failed['hit'], failed['total'], failed['minimum_met']) == (2, 6, True), failed
    old = artifact.read_bytes()
    for target in ('native', 'interp'):
        for name in ('early exit', 'aborted'):
            result = invoke('--coverage', '-t', target, '-k', name, '--min-coverage=0', f'--lcov={LCOV}')
            assert result.returncode == 1, result
            report = json.loads(result.stdout)
            assert report['total'] == 1 and report['passed'] + report['failed'] == 1, result
            assert [case['name'] for case in report['cases']] == [name], result
            incomplete = report['coverage']
            assert incomplete['complete'] is False and incomplete['selected_tests'] == 1, incomplete
            assert incomplete['minimum'] == 0 and incomplete['minimum_met'] is None, incomplete
            assert incomplete['hit'] == 0 and not incomplete['lcov_written'] and artifact.read_bytes() == old, incomplete
    (root / ENTRIES_SOURCE).write_text(ENTRIES, encoding='utf-8')

    (root / 'cannot-replace').mkdir()
    write_error = invoke('--coverage', '--lcov=cannot-replace')
    coverage_report(write_error, code=1, selected=2, cases=PASS_CASES)
    assert (root / 'cannot-replace').is_dir() and write_error.stderr, write_error
    assert not json.loads(write_error.stdout)['coverage']['lcov_written']

    (root / 'broken.qq').write_text('value() int: "bad"\n', encoding='utf-8')
    check_error = invoke('broken.qq', '--coverage', '--min-coverage=0', f'--lcov={LCOV}')
    result = case_report(check_error, code=1, total=3, failed=1)
    assert result['coverage']['complete'] is False and result['coverage']['minimum_met'] is None
    assert artifact.read_bytes() == old


def check_errors(invoke):
    recovered = coverage_report(
        invoke('--coverage', '-k', 'recovered', source=ERRORS_SOURCE), selected=1, cases=[('recovered', True)],
    )
    assert kind_counts(recovered, 'function') == (3, 3), recovered
    hit, total = kind_counts(recovered, 'error')
    assert 0 < hit < total, recovered
    assert ('error', 'choose', 3, 'denied') in points(recovered, ERRORS_SOURCE), recovered
    assert ('error', 'choose', 2, 'offline') not in points(recovered, ERRORS_SOURCE), recovered

    full = coverage_report(
        invoke('--coverage', source=ERRORS_SOURCE), selected=2, cases=[('recovered', True), ('denied', True)],
    )
    full_hit, full_total = kind_counts(full, 'error')
    assert full_total == total and full_hit > hit, full
    assert ('error', 'choose', 3, 'denied') not in points(full, ERRORS_SOURCE), full


def check_flags(invoke, root):
    artifact = root / LCOV
    old = artifact.read_bytes()
    for flags in (
        ('--min-coverage', '50'), ('--lcov', LCOV),
        ('--coverage', '--min-coverage'), ('--coverage', '--lcov'),
        ('--coverage', '--min-coverage=-1'), ('--coverage', '--min-coverage=101'),
        ('--coverage', '--min-coverage=66.5'), ('--coverage', '--min-coverage=+1'),
        ('--coverage', '--min-coverage=0', '--min-coverage=50'),
        ('--coverage', '--lcov='), ('--coverage', '--lcov', LCOV, '--lcov=elsewhere'),
        ('--coverage', '--interleave'), ('--coverage', '--strict-borrows'),
        ('--coverage', '-t', 'x86_64-linux'), ('--coverage', '-t', 'wasm32'), ('--coverage', '--freestanding'),
        ('--coverage', '--doc'), ('--coverage', '--diff'), ('--coverage', '--trace'),
    ):
        result = invoke(*flags)
        assert result.returncode == 2 and result.stderr and 'coverage fixture output' not in result.stderr, result
    help_filter = invoke('--coverage', '-k', '--help')
    coverage_report(help_filter, code=1, selected=0, complete=False, cases=[])
    alias = invoke('--coverage', command='d')
    assert alias.returncode == 2 and alias.stderr, alias
    for token in ('--coverage', '--min-coverage=50', '--lcov=ignore.info'):
        ordinary = case_report(invoke('-t', 'native', '-k', token), code=0, total=0, failed=0, cases=[])
        assert 'coverage' not in ordinary, ordinary
    trailing = case_report(invoke('-t', 'native', '--', '--coverage'), code=0, total=2, failed=0, cases=PASS_CASES)
    assert 'coverage' not in trailing, trailing
    assert artifact.read_bytes() == old and not (root / 'ignore.info').exists()


def check_skips(invoke, root):
    # An unsupported call invalidates the whole case, including its earlier hits.
    source = 'unsupported.qq'
    (root / source).write_text("""\
extern unsupported_host_call(x i32) i32 uses mem
twice(v uint) uint: v*2
partial() i32 uses mem: trust {unsupported_host_call(-3)}
test "works": assert(twice(2)==4)
test "skip": assert(partial()==3)
""", encoding='utf-8')
    flags = ('--coverage', '-t', 'interp', '--min-coverage=0', '--lcov', LCOV)
    artifact = root / LCOV
    artifact.write_bytes(b'unchanged')
    result = invoke(*flags, source=source)
    assert result.returncode == 1, result
    report = json.loads(result.stdout)
    assert (report['passed'], report['skipped'], report['failed']) == (1, 1, 0), report
    coverage = report['coverage']
    assert coverage['target'] == 'interp' and not coverage['complete'] and coverage['selected_tests'] == 2, report
    assert coverage['minimum_met'] is None and not coverage['lcov_written'], report
    assert (coverage['hit'], coverage['total']) == (2, 5) and artifact.read_bytes() == b'unchanged', report
    assert {site['function'] for site in coverage['uncovered']} == {'partial'}, report
    selected = coverage_report(invoke(*flags, '-k', 'works', source=source), selected=1, target='interp')
    assert selected['minimum_met'] and selected['lcov_written'] and b'FNDA:0,partial' in artifact.read_bytes()


def check_binding_while(invoke, root):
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
    flags = ('--coverage', '-t', 'interp', '--lcov', LCOV)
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
    if 'BRH:10' not in (root / LCOV).read_text(encoding='utf-8').splitlines():
        raise AssertionError('Missing binding-while branch hit count in LCOV')


def check_type_roots(compiler, root, sdk):
    # Two checked modules can have the same short name in different loads.
    root.mkdir()
    (root / 'qq.toml').write_text('name="types"\nentry="src/common.qq"\n')
    files = []
    for name in ('one', 'two'):
        path = Path('src', name, 'case.qq')
        (root / path.parent).mkdir(parents=True)
        (root / path).write_text(f"""\
import common
struct Token: value int
test "{name}": assert(common.id(Token{{7}}).value==7)
""")
        files.append(path.as_posix())
    (root / 'src/common.qq').write_text('id<T>(v T) T: v\n')
    for target in ('native', 'interp'):
        for first, second in (files, files[::-1]):
            result = run(compiler, root, sdk, second, '--coverage', '-t', target, '-k', 'one',
                         '--min-coverage=100', source=first)
            data = coverage_report(result, code=1, selected=1, target=target)
            assert kind_counts(data, 'function') == (1, 1) and kind_counts(data, 'instantiation') == (1, 2), data
            assert not data['minimum_met'] and {s['function'] for s in data['uncovered']} == {'id<src/two/case.Token>'}, data

    # These distinct closure types get the same expression index in separate loads.
    (root / 'src/common.qq').write_text('apply<F>(f F) uint: if f(4)==5: 1 else: 2\n')
    for i, path in enumerate(files, 1):
        (root / path).write_text(f"""\
import common
test "{i}": assert(common.apply(move |x: uint| {{ x+{i} }})=={i})
""")
    for target in ('native', 'interp'):
        result = run(compiler, root, sdk, files[1], '--coverage', '-t', target, '--min-coverage=100',
                     '--lcov', LCOV, source=files[0])
        data = coverage_report(result, code=1, selected=2, target=target)
        assert kind_counts(data, 'instantiation') == (2, 2) and kind_counts(data, 'branch') == (2, 4), data
        assert {(s['function'], s['outcome']) for s in data['uncovered'] if s['kind'] == 'branch'} == {
            ('apply<src/one/case.<lambda@2:31>>', 'false'), ('apply<src/two/case.<lambda@2:31>>', 'true'),
        }, data
        records = (root / LCOV).read_text().splitlines()
        assert 'BRF:4' in records and 'BRH:2' in records, records


def check_sdk_root(compiler, root):
    # The SDK root has a template that only the application instantiates.
    sdk = root / 'std'
    sdk.mkdir()
    (sdk / 'helper.qq').write_text('number() int: 1\n')
    (sdk / 'values.qq').write_text("""\
import std/helper
mut FLAG bool = true && false
read<T>(v T) T: v
unused<T>(v T) T: v
test "library": assert(!FLAG&&helper.number()==1)
""")
    (root / 'client.qq').write_text("""\
import std/values
call() int: values.read<int>(7)
test "application": assert(call()==7)
""")
    for target in ('native', 'interp'):
        def measure(*files):
            result = run(compiler, root, sdk, '--coverage', '-t', target, *files[1:], source=files[0])
            return coverage_report(result, selected=len(files), target=target)

        app = measure('client.qq')
        assert (app['hit'], app['total']) == (2, 2), app
        library = measure('std/values.qq')
        assert kind_counts(library, 'function') == (0, 2) and kind_counts(library, 'branch') == (1, 2), library
        both = measure('client.qq', './std/values.qq')
        assert both == measure('std/values.qq', 'client.qq'), both
        assert kind_counts(both, 'function') == (2, 3) and kind_counts(both, 'instantiation') == (1, 1), both
        assert points(both, 'values.qq') == {('function', 'unused', 4, ''), ('branch', '<init FLAG>', 2, '')}, both


def check_workspace(compiler, root, sdk):
    # The same source is both the units member root and an import of two other roots.
    for member in ('app', 'client', 'units'):
        (root / member / 'src').mkdir(parents=True)
    (root / 'qq.toml').write_text('[workspace]\nmembers=["app","client","units"]\n')
    (root / 'units/qq.toml').write_text('name="units"\nentry="src/lib.qq"\n')
    shared = root / 'units/src/lib.qq'
    shared.write_text('left() int: 2\nright() int: 3\nunused() int: 4\n')
    for member, name, value in [('app', 'left', 2), ('client', 'right', 3)]:
        (root / member / 'qq.toml').write_text(
            f'name="{member}"\nentry="src/main.qq"\n[deps]\nunits={{path="../units"}}\n'
        )
        (root / member / 'src/main.qq').write_text(
            f'import units\ntest "{member}": assert(units.{name}()=={value})\n'
        )
    sync = subprocess.run([compiler, 'sync', '--json'], cwd=root, capture_output=True, timeout=15)
    assert sync.returncode == 0, sync
    for selected, flags in [(2, []), (1, ['-k', 'client'])]:
        result = run(compiler, root, sdk, '--coverage', '--lcov', LCOV, *flags, source='--workspace')
        data = coverage_report(result, selected=selected)
        assert (data['hit'], data['total']) == (selected * 2, 6), data
        missing = {site['function'] for site in data['uncovered']}
        assert missing == ({'unused'} if selected == 2 else {'left', 'unused'}), data
        records = (root / LCOV).read_text(encoding='utf-8').splitlines()
        assert [Path(s[3:]).resolve() for s in records if s.startswith('SF:')] == [shared.resolve()]
        assert 'FNF:3' in records and f'FNH:{selected}' in records, records


def check_sdk_body(args, root):
    # A host CRC shortcut can skip the measured source body on hardware with PCLMUL.
    case = root / 'checksum.qq'
    case.write_text('import std/bytes\ntest "long input": assert(bytes.crc32("abcdefghijklmnopqrst")!=0)\n', encoding='utf-8')
    flags = ('--coverage', args.std / 'bytes.qq', '-k', 'long input')

    def measure(target):
        result = run(args.qq, root, args.std, *flags, '-t', target, source=case.name)
        return coverage_report(result, selected=1, target=target)

    native = measure('native')
    assert kind_counts(native, 'function')[0] >= 2, native
    assert measure('interp') == {**native, 'target': 'interp'}, native


def check_outputs(args, root):
    root.mkdir()
    child = root / 'child'
    child.mkdir()
    entry, module = root / 'entry.qq', root / 'value.qq'
    entry.write_text('import value\ntest "one": assert(value.answer()==42)\n', encoding='utf-8')
    module.write_text('pub answer() int: 42\n', encoding='utf-8')
    # The root has no measured sites. The imported file is also an input,
    # including when the output path reaches it under a different spelling.
    for target, item in (('native', entry), ('interp', module)):
        original = item.read_bytes()
        output = child / '..' / item.name
        result = run(args.qq, root, args.std, '--coverage', '-t', target, '--lcov', output, source=entry.name)
        coverage = coverage_report(result, code=1, selected=1, target=target)
        assert coverage['lcov_written'] is False and 'input file' in result.stderr, result
        assert item.read_bytes() == original, item


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda arg: Path(arg).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-test-coverage-') as directory:
        root = Path(directory)
        (root / ENTRIES_SOURCE).write_text(ENTRIES, encoding='utf-8')
        (root / ERRORS_SOURCE).write_text(ERRORS, encoding='utf-8')

        def invoke(*flags, **kwargs):
            return run(args.qq, root, args.std, *flags, **kwargs)

        check_sdk_body(args, root)
        check_outputs(args, root / 'outputs')
        check_entries(invoke, root)
        check_failures(invoke, root)
        check_errors(invoke)
        check_flags(invoke, root)
        check_skips(invoke, root)
        check_binding_while(invoke, root)
        check_type_roots(args.qq, root / 'types', args.std)
        check_sdk_root(args.qq, root)
        check_workspace(args.qq, root / "ws", args.std)
        print('selfhost test coverage passed')


if __name__ == '__main__':
    main()
