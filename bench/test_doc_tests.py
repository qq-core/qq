#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check opt-in tests in documentation fences through both CLI entry points."""

import argparse
import json
import os
from pathlib import Path
import re
import subprocess
from tempfile import TemporaryDirectory

from seed_fixture import ROOT, seed_copy
from test_diag_timeline import require


GUIDE = '''/// The documented function is available to its examples.
///
/// ````qq test
/// import adjacent
/// import fixture
/// import guide
///
/// local() int: 2
/// test "linked example":
///  assert(local() + adjacent.answer() + fixture.value() + guide.documented() == 79)
/// ````
///
/// ~~~qq test
/// local() int: 5
/// test "isolated example": assert(local() == 5)
/// ~~~
///
/// ````qq
/// ```qq test
/// test "unmarked code": assert(false)
/// ```
/// ````
pkg documented() int: 35

text() str: r"Raw string starts here.
/// ```qq test
/// literal content is not a program
/// ```
"

test "ordinary": assert(documented() == 35)
'''
NESTED = '''/// ```qq test
/// test "nested example": assert(ready())
/// ready() bool: true
/// ```
ready() bool: false
'''
BAD_COLUMN = '''/// ```qq test
/// test "bad column":
///  assert("é" != "" && unknown_name)
/// ```
value() int: 0
'''
BAD_OWNERSHIP = '''/// ```qq test
/// import std/str as text
/// finish(label str,b text.Buf) uses alloc:
///  assert(b.as_str()==label)
///  b.close()
/// consume(b text.Buf) uses alloc: finish("héllo",b)
/// test "unicode timeline":
///  greeting=text.buf_from("héllo")
///  defer greeting.close()
///  finish("héllo",greeting)
/// test "checked repair":
///  buffer=text.buf_from("héllo")
///  defer buffer.close()
///  consume(buffer)
/// ```
value() int: 0
'''
BAD_RUNTIME = '''/// ```qq test
/// test "failed assertion":
///  total = 2
///  assert(total == 3)
/// ```
value() int: 0
'''
BAD_IMPORT = '''/// ~~~qq test
/// import bad_dependency
/// test "dependency diagnostic": assert(bad_dependency.answer() == 42)
/// ~~~
value() int: 0
'''
BAD_DEPENDENCY = '''/// This declaration is part of a real imported file.
answer() int: dependency_unknown
'''
UNCLOSED = '''/// A documentation fence without a closing marker.
///
/// ```qq test
/// test "unterminated": assert(true)
value() int: 0
test "ordinary beside fence": assert(value() == 0)
'''


def put(path, source, *, crlf=False):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes((source.replace('\n', '\r\n') if crlf else source).encode('utf-8'))


def run(compiler, root, std, *args):
    return subprocess.run(
        [compiler, *args], cwd=root, env=dict(os.environ, QQ_STD=str(std)),
        capture_output=True, encoding='utf-8', timeout=45,
    )


def prepare(qq, root, std):
    app = root / 'app'
    put(app / 'qq.toml', 'name = "app"\nversion = "1.0.0"\n[dev-deps]\nfixture = { path = "../fixture" }\n')
    put(root / 'fixture/qq.toml', 'name = "fixture"\nversion = "1.0.0"\n')
    put(root / 'fixture/src/lib.qq', 'value() int: 17\n')
    put(app / 'src/main.qq', 'main() int: 0\n')
    put(app / 'src/adjacent.qq', 'answer() int: 25\n')
    put(app / 'src/guide.qq', GUIDE)
    put(app / 'src/nested/other.qq', NESTED)
    put(app / 'checks/bad_column.qq', BAD_COLUMN, crlf=True)
    put(app / 'checks/bad_ownership.qq', BAD_OWNERSHIP, crlf=True)
    put(app / 'checks/bad_runtime.qq', BAD_RUNTIME)
    put(app / 'checks/bad_import.qq', BAD_IMPORT)
    put(app / 'checks/bad_dependency.qq', BAD_DEPENDENCY)
    put(app / 'checks/unclosed.qq', UNCLOSED)
    put(app / 'checks/broken_project/qq.toml', 'name = [\n')
    put(app / 'checks/broken_project/load.qq', BAD_RUNTIME)
    synced = run(qq, app, std, 'sync', '--json')
    require(synced.returncode == 0, synced)
    require('name = "fixture"' in (app / 'qq.lock').read_text(encoding='utf-8'), synced)
    return app


def check_cases(result, *cases):
    expected = sorted(cases)
    passed = sum(ok for _, _, ok in cases)
    failed = len(cases) - passed
    require(result.returncode == int(failed > 0), result)
    report = json.loads(result.stdout)
    counts = report['total'], report['passed'], report['failed']
    require(counts == (len(cases), passed, failed), result)
    actual = sorted(
        (case['file'].replace('\\', '/').rsplit('/', 1)[-1], case['name'], case['ok'])
        for case in report['cases']
    )
    require(actual == expected, result)


def position(source, marker):
    (line, raw), = ((i, row) for i, row in enumerate(source.splitlines(), 1) if marker in row)
    return line, raw.index(marker) + 1


def check_location(result, file, line, col=None):
    require(result.returncode != 0, result)
    path = f'{file}:{line}'
    if col is not None:
        path += f':{col}'
    # The compiler can choose either a project-relative or an absolute file name.
    match = re.search(rf'(?<![\w.-]){re.escape(path)}(?!\d)', result.stdout + result.stderr)
    require(match, result)


def check(compiler, app, std):
    def test(*args):
        return run(compiler, app, std, 'test', '--no-cache', *args)

    linked = ('guide.qq', 'linked example', True)
    isolated = ('guide.qq', 'isolated example', True)
    nested = ('other.qq', 'nested example', True)
    check_cases(test('--doc', '--json', '-t', 'interp', 'src/guide.qq'), linked, isolated)
    check_cases(test('--doc', '--json', 'src'), linked, isolated, nested)
    check_cases(test('src', '--doc', '--json', '-k', 'isolated'), isolated)
    for flags in ([], ['--allow-empty']):
        miss = test('src', '--doc', '--json', '--filter', 'ordinary', *flags)
        require(miss.returncode == 0 and not miss.stderr, miss)
        require(json.loads(miss.stdout) == dict(total=0, passed=0, failed=0), miss)
    check_cases(test('--doc', '--json', '--'), linked, isolated, nested)
    tail = test('--doc', '--json', '--', 'absent.qq')
    require(tail.returncode == 2 and not tail.stdout, tail)
    require(tail.stderr == 'qq test --doc: pass source paths before --\n', tail)
    check_cases(test('--json', '-t', 'interp', 'src', 'checks/unclosed.qq'),
                ('guide.qq', 'ordinary', True), ('unclosed.qq', 'ordinary beside fence', True))

    line, col = position(BAD_COLUMN, 'unknown_name')
    check_location(test('--doc', 'checks/bad_column.qq'), 'bad_column.qq', line, col)
    owner = test('--doc', '--json', 'checks/bad_ownership.qq')
    check_cases(owner, ('bad_ownership.qq', '<check>', False))
    line, col = position(BAD_OWNERSHIP, 'greeting)')
    cleanup_line, cleanup_col = position(BAD_OWNERSHIP, 'defer greeting')
    check_location(owner, 'bad_ownership.qq', line, col)
    chain = f'timeline: conflicting move at {line}:{col} -> deferred cleanup at {cleanup_line}:{cleanup_col}'
    require(chain in owner.stderr, owner)
    require('help: use `buffer.take()`' in owner.stderr, owner)
    line, col = position(BAD_DEPENDENCY, 'dependency_unknown')
    check_location(test('--doc', 'checks/bad_import.qq'), 'bad_dependency.qq', line, col)
    failure = ('bad_runtime.qq', 'failed assertion', False)
    runtime = test('--doc', '--json', 'checks/bad_runtime.qq')
    check_cases(runtime, failure)
    line, _ = position(BAD_RUNTIME, 'assert(total')
    detail = json.loads(runtime.stdout)['cases'][0]['detail']
    require(re.search(rf'bad_runtime\.qq:{line}$', detail), runtime)
    check_location(test('--doc', 'checks/bad_runtime.qq'), 'bad_runtime.qq', line)
    line, col = position(BAD_RUNTIME, '```qq test')
    check_location(test('--doc', 'checks/broken_project/load.qq'), 'load.qq', line, col)
    unsupported = test('--doc', '-t', 'native', 'src/guide.qq')
    require(unsupported.returncode == 2 and 'interpreter' in unsupported.stderr, unsupported)
    line, _ = position(UNCLOSED, '```qq test')
    check_location(test('--doc', 'checks/unclosed.qq'), 'unclosed.qq', line)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path, default=ROOT / 'target/release/qqc')
    parser.add_argument('--std', type=Path, default=ROOT / 'std')
    args = parser.parse_args()
    qq, qqc, std = args.qq.resolve(), args.qqc.resolve(), args.std.resolve()
    with TemporaryDirectory(prefix='qq-doc-tests-') as directory:
        root = Path(directory).resolve()
        app = prepare(qq, root, std)
        seed = seed_copy(root, qqc, forward_to=qq)
        for compiler in (qq, seed):
            check(compiler, app, std)
    print('Documentation test checks passed')


if __name__ == '__main__':
    main()
