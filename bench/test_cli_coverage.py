#!/usr/bin/env python3
"""Check test coverage, filtering, workspace source identity and report publication."""

import json
from pathlib import Path
import subprocess
import tempfile

from coverage_lcov import check_inputs
from coverage_cases import (
    ENTRIES_SOURCE, case_report, check_binding_while, coverage_report, kind_counts, parse_args, run,
)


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

ERRORS_SOURCE = 'errors.qq'
LCOV = 'coverage output.info'
PASS_CASES = [('first case', True), ('second case', True)]


def _require(condition):
    if not condition:
        raise AssertionError


def points(coverage, source):
    sites = coverage['uncovered']
    if not (all(Path(site['file']).name == source and site['line'] > 0 and site['column'] > 0 for site in sites)):
        raise AssertionError(sites)
    return {(site['kind'], site['function'], site['line'], site['error']) for site in sites}


def check_lcov(text):
    lines = text.splitlines()
    sources = [line[3:] for line in lines if line.startswith('SF:')]
    if not ([Path(path).name for path in sources] == [ENTRIES_SOURCE]):
        raise AssertionError(text)
    if not (lines.count('end_of_record') == 1):
        raise AssertionError(text)
    declarations = dict(line[3:].split(',', 1) for line in lines if line.startswith('FN:'))
    if not (declarations == {'4': 'first', '5': 'second', '6': 'unused'}):
        raise AssertionError(text)
    functions = {name: int(hit) for hit, name in (line[5:].split(',', 1) for line in lines if line.startswith('FNDA:'))}
    if not (set(functions) == {'first', 'second', 'unused'}):
        raise AssertionError(text)
    if not (functions['first'] > 0 and functions['second'] > 0 and functions['unused'] == 0):
        raise AssertionError(text)
    data = {int(line): int(hit) for line, hit, *_ in (line[3:].split(',') for line in lines if line.startswith('DA:'))}
    if not (set(data) == {4, 5, 6} and data[4] > 0 and data[5] > 0 and data[6] == 0):
        raise AssertionError(text)


def check_entries(invoke, root):
    artifact = root / LCOV
    result = invoke('--coverage', '--min-coverage', '66', '--lcov', LCOV)
    base = coverage_report(result, selected=2, cases=PASS_CASES)
    if not ('coverage fixture output' in result.stderr):
        raise AssertionError(result)
    if not ((base['hit'], base['total'], base['minimum'], base['minimum_met']) == (4, 6, 66, True)):
        raise AssertionError(base)
    if not (66 <= base['percent'] < 67):
        raise AssertionError(base)
    if not (kind_counts(base, 'function') == (2, 3) and kind_counts(base, 'error') == (0, 0)):
        raise AssertionError(base)
    if not (
        {(kind, fn, line) for kind, fn, line, _ in points(base, ENTRIES_SOURCE)} == {
        ('function', 'unused', 6), ('statement', 'unused', 6),
    }
    ):
        raise AssertionError(base)
    text = artifact.read_text(encoding='utf-8')
    check_lcov(text)

    explicit = invoke('--coverage', '-t', 'native', '--min-coverage=66', f'--lcov={LCOV}', '--fail-only')
    if not (coverage_report(explicit, selected=2, cases=[]) == base):
        raise AssertionError(explicit)
    _require(artifact.read_text(encoding='utf-8') == text)
    ordinary = case_report(invoke('-t', 'native'), code=0, total=2, failed=0, cases=PASS_CASES)
    if not ('coverage' not in ordinary):
        raise AssertionError(ordinary)

    artifact.unlink()
    high = coverage_report(invoke('--coverage', '--min-coverage=67', f'--lcov={LCOV}'), code=1, selected=2, cases=PASS_CASES)
    if not ((high['hit'], high['total'], high['minimum'], high['minimum_met']) == (4, 6, 67, False)):
        raise AssertionError(high)
    _require(artifact.read_text(encoding='utf-8') == text)

    filtered = coverage_report(invoke('--coverage', '-k', 'second'), selected=1, cases=PASS_CASES[1:])
    if not ((filtered['hit'], filtered['total']) == (2, 6)):
        raise AssertionError(filtered)
    if not (
        {(kind, fn, line) for kind, fn, line, _ in points(filtered, ENTRIES_SOURCE)} == {
        ('function', 'first', 4), ('function', 'unused', 6),
        ('statement', 'first', 4), ('statement', 'unused', 6),
    }
    ):
        raise AssertionError(filtered)

    empty = coverage_report(
        invoke('--coverage', '-k', 'nothing matches', '--min-coverage=0', f'--lcov={LCOV}'),
        code=1, selected=0, complete=False, cases=[],
    )
    if not (empty['minimum_met'] is None):
        raise AssertionError(empty)
    _require(artifact.read_text(encoding='utf-8') == text)


def check_input_exit(invoke, root):
    # Either input can return before the first comparison reaches a decision.
    source = root / 'early.qq'
    for op, tail in (('in', ','), ('<', ' <')):
        source.write_text(f"""\
read(a,b ?int) bool:
 y=(
  int(
   a
   ?? return false) {op}
  int(
   b
   ?? return false){tail}
  2
 )
 y
test "left": assert(!read(none,2))
test "right": assert(!read(2,none))
""", encoding='utf-8')
        for target in ('native', 'interp'):
            for case, second in (('left', 0), ('right', 1)):
                result = invoke('--coverage', '-t', target, '-k', case, '--lcov', LCOV, source=source.name)
                report = coverage_report(result, selected=1, target=target)
                rows = (root / LCOV).read_text(encoding='utf-8').splitlines()
                expected = {
                    'DA:3,1', 'DA:4,1', f'DA:6,{second}', f'DA:7,{second}', 'DA:9,0',
                    'BRDA:9,2,0,-', 'BRDA:9,2,1,-', 'BRF:6',
                }
                if not expected.issubset(rows) or (report['hit'], report['total']) != (4 + second, 11):
                    raise AssertionError((op, target, case, report, rows))


def check_failures(invoke, root):
    (root / ENTRIES_SOURCE).write_text(ENTRIES + FAIL_AND_EXIT, encoding='utf-8')
    artifact = root / LCOV
    failed = coverage_report(
        invoke('--coverage', '-k', 'ordinary failure', '--min-coverage=1', f'--lcov={LCOV}'),
        code=1, selected=1, failed=1, cases=[('ordinary failure', False)],
    )
    if not ((failed['hit'], failed['total'], failed['minimum_met']) == (2, 6, True)):
        raise AssertionError(failed)
    old = artifact.read_bytes()
    for target in ('native', 'interp'):
        for name in ('early exit', 'aborted'):
            result = invoke('--coverage', '-t', target, '-k', name, '--min-coverage=0', f'--lcov={LCOV}')
            if not (result.returncode == 1):
                raise AssertionError(result)
            report = json.loads(result.stdout)
            if not (report['total'] == 1 and report['passed'] + report['failed'] == 1):
                raise AssertionError(result)
            if not ([case['name'] for case in report['cases']] == [name]):
                raise AssertionError(result)
            incomplete = report['coverage']
            if not (incomplete['complete'] is False and incomplete['selected_tests'] == 1):
                raise AssertionError(incomplete)
            if not (incomplete['minimum'] == 0 and incomplete['minimum_met'] is None):
                raise AssertionError(incomplete)
            if not (incomplete['hit'] == 0 and not incomplete['lcov_written'] and artifact.read_bytes() == old):
                raise AssertionError(incomplete)
    (root / ENTRIES_SOURCE).write_text(ENTRIES, encoding='utf-8')

    (root / 'cannot-replace').mkdir()
    write_error = invoke('--coverage', '--lcov=cannot-replace')
    coverage_report(write_error, code=1, selected=2, cases=PASS_CASES)
    if not ((root / 'cannot-replace').is_dir() and write_error.stderr):
        raise AssertionError(write_error)
    _require(not json.loads(write_error.stdout)['coverage']['lcov_written'])

    (root / 'broken.qq').write_text('value() int: "bad"\n', encoding='utf-8')
    check_error = invoke('broken.qq', '--coverage', '--min-coverage=0', f'--lcov={LCOV}')
    result = case_report(check_error, code=1, total=3, failed=1)
    _require(result['coverage']['complete'] is False and result['coverage']['minimum_met'] is None)
    _require(artifact.read_bytes() == old)


def check_errors(invoke):
    recovered = coverage_report(
        invoke('--coverage', '-k', 'recovered', source=ERRORS_SOURCE), selected=1, cases=[('recovered', True)],
    )
    if not (kind_counts(recovered, 'function') == (3, 3)):
        raise AssertionError(recovered)
    hit, total = kind_counts(recovered, 'error')
    if not (0 < hit < total):
        raise AssertionError(recovered)
    if not (('error', 'choose', 3, 'denied') in points(recovered, ERRORS_SOURCE)):
        raise AssertionError(recovered)
    if not (('error', 'choose', 2, 'offline') not in points(recovered, ERRORS_SOURCE)):
        raise AssertionError(recovered)

    full = coverage_report(
        invoke('--coverage', source=ERRORS_SOURCE), selected=2, cases=[('recovered', True), ('denied', True)],
    )
    full_hit, full_total = kind_counts(full, 'error')
    if not (full_total == total and full_hit > hit):
        raise AssertionError(full)
    if not (('error', 'choose', 3, 'denied') not in points(full, ERRORS_SOURCE)):
        raise AssertionError(full)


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
        if not (result.returncode == 2 and result.stderr and 'coverage fixture output' not in result.stderr):
            raise AssertionError(result)
    help_filter = invoke('--coverage', '-k', '--help')
    coverage_report(help_filter, code=1, selected=0, complete=False, cases=[])
    alias = invoke('--coverage', command='d')
    if not (alias.returncode == 2 and alias.stderr):
        raise AssertionError(alias)
    for token in ('--coverage', '--min-coverage=50', '--lcov=ignore.info'):
        ordinary = case_report(invoke('-t', 'native', '-k', token), code=0, total=0, failed=0, cases=[])
        if not ('coverage' not in ordinary):
            raise AssertionError(ordinary)
    trailing = case_report(invoke('-t', 'native', '--', '--coverage'), code=0, total=2, failed=0, cases=PASS_CASES)
    if not ('coverage' not in trailing):
        raise AssertionError(trailing)
    _require(artifact.read_bytes() == old and not (root / 'ignore.info').exists())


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
    if not (result.returncode == 1):
        raise AssertionError(result)
    report = json.loads(result.stdout)
    if not ((report['passed'], report['skipped'], report['failed']) == (1, 1, 0)):
        raise AssertionError(report)
    coverage = report['coverage']
    if not (coverage['target'] == 'interp' and not coverage['complete'] and coverage['selected_tests'] == 2):
        raise AssertionError(report)
    if not (coverage['minimum_met'] is None and not coverage['lcov_written']):
        raise AssertionError(report)
    if not ((coverage['hit'], coverage['total']) == (2, 5) and artifact.read_bytes() == b'unchanged'):
        raise AssertionError(report)
    if not ({site['function'] for site in coverage['uncovered']} == {'partial'}):
        raise AssertionError(report)
    selected = coverage_report(invoke(*flags, '-k', 'works', source=source), selected=1, target='interp')
    _require(selected['minimum_met'] and selected['lcov_written'] and b'FNDA:0,partial' in artifact.read_bytes())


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
            if not (kind_counts(data, 'function') == (1, 1) and kind_counts(data, 'instantiation') == (1, 2)):
                raise AssertionError(data)
            if not (not data['minimum_met'] and {s['function'] for s in data['uncovered']} == {'id<src/two/case.Token>'}):
                raise AssertionError(data)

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
        if not (kind_counts(data, 'instantiation') == (2, 2) and kind_counts(data, 'branch') == (2, 4)):
            raise AssertionError(data)
        if not (
            {(s['function'], s['outcome']) for s in data['uncovered'] if s['kind'] == 'branch'} == {
            ('apply<src/one/case.<lambda@2:31>>', 'false'), ('apply<src/two/case.<lambda@2:31>>', 'true'),
        }
        ):
            raise AssertionError(data)
        records = (root / LCOV).read_text().splitlines()
        if not ('BRF:4' in records and 'BRH:2' in records):
            raise AssertionError(records)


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
        if not ((app['hit'], app['total']) == (2, 2)):
            raise AssertionError(app)
        library = measure('std/values.qq')
        if not (kind_counts(library, 'function') == (0, 2) and kind_counts(library, 'branch') == (1, 2)):
            raise AssertionError(library)
        both = measure('client.qq', './std/values.qq')
        if not (both == measure('std/values.qq', 'client.qq')):
            raise AssertionError(both)
        if not (kind_counts(both, 'function') == (2, 3) and kind_counts(both, 'instantiation') == (1, 1)):
            raise AssertionError(both)
        if not (points(both, 'values.qq') == {('function', 'unused', 4, ''), ('branch', '<init FLAG>', 2, '')}):
            raise AssertionError(both)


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
    if not (sync.returncode == 0):
        raise AssertionError(sync)
    for selected, flags in [(2, []), (1, ['-k', 'client'])]:
        result = run(compiler, root, sdk, '--coverage', '--lcov', LCOV, *flags, source='--workspace')
        data = coverage_report(result, selected=selected)
        if not ((data['hit'], data['total']) == (selected * 2, 6)):
            raise AssertionError(data)
        missing = {site['function'] for site in data['uncovered']}
        if not (missing == ({'unused'} if selected == 2 else {'left', 'unused'})):
            raise AssertionError(data)
        records = (root / LCOV).read_text(encoding='utf-8').splitlines()
        _require([Path(s[3:]).resolve() for s in records if s.startswith('SF:')] == [shared.resolve()])
        if not ('FNF:3' in records and f'FNH:{selected}' in records):
            raise AssertionError(records)


def check_sdk_body(args, root):
    # A host CRC shortcut can skip the measured source body on hardware with PCLMUL.
    case = root / 'checksum.qq'
    case.write_text('import std/bytes\ntest "long input": assert(bytes.crc32("abcdefghijklmnopqrst")!=0)\n', encoding='utf-8')
    flags = ('--coverage', args.std / 'bytes.qq', '-k', 'long input')

    def measure(target):
        result = run(args.qq, root, args.std, *flags, '-t', target, source=case.name)
        return coverage_report(result, selected=1, target=target)

    native = measure('native')
    if not (kind_counts(native, 'function')[0] >= 2):
        raise AssertionError(native)
    if not (measure('interp') == {**native, 'target': 'interp'}):
        raise AssertionError(native)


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
        if not (coverage['lcov_written'] is False and 'input file' in result.stderr):
            raise AssertionError(result)
        if not (item.read_bytes() == original):
            raise AssertionError(item)


def main():
    args = parse_args(__doc__)
    with tempfile.TemporaryDirectory(prefix='qq-test-coverage-') as directory:
        root = Path(directory)
        (root / ENTRIES_SOURCE).write_text(ENTRIES, encoding='utf-8')
        (root / ERRORS_SOURCE).write_text(ERRORS, encoding='utf-8')

        def invoke(*flags, **kwargs):
            return run(args.qq, root, args.std, *flags, **kwargs)

        check_sdk_body(args, root)
        check_outputs(args, root / 'outputs')
        check_input_exit(invoke, root)
        check_entries(invoke, root)
        check_failures(invoke, root)
        check_errors(invoke)
        check_flags(invoke, root)
        check_skips(invoke, root)
        check_inputs(invoke, root, LCOV)
        check_binding_while(invoke, root, root / LCOV)
        check_type_roots(args.qq, root / 'types', args.std)
        check_sdk_root(args.qq, root)
        check_workspace(args.qq, root / "ws", args.std)
        print('selfhost test coverage passed')


if __name__ == '__main__':
    main()
