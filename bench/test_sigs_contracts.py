#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Keep signature contract clauses complete in text and JSON."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


SOURCE = '''extern probe(n uint) uint req ( n < 9 ) && n > 0 ens ret < 9
head(a,b uint) uint req ( a < 9 ) && b < 8 ens ret < 9: a
range(s []uint,a,b uint) uint req 0 <= a < b <= s.len req s[a] in (1,2) ens ret < 9: s[a]
limit(s str) bool req ( s != "))" ) && s.len > 0 ens ret: true
generic<T>(x T,n uint) T req ((n < 9)): x
choices(v uint) bool req ( if v > 3 { true } else { false } ) && v < 10: true
struct Limit: value uint
Limit.clip(n uint) uint req n>value: n
body(n uint) uint {
 req n>0
 ens ret>=n
 n
}
plain() uint: 7
'''

SOURCE_CLAUSES = {
    'probe': {'req': ['( n < 9 ) && n > 0'], 'ens': ['ret < 9']},
    'head': {'req': ['( a < 9 ) && b < 8'], 'ens': ['ret < 9']},
    'range': {'req': ['0 <= a < b <= s.len', 's[a] in (1,2)'], 'ens': ['ret < 9']},
    'limit': {'req': ['( s != "))" ) && s.len > 0'], 'ens': ['ret']},
    'generic': {'req': ['((n < 9))']},
    'choices': {'req': ['( if v > 3 { true } else { false } ) && v < 10']},
    'Limit.clip': {'req': ['n>value']},
    'body': {'req': ['n>0'], 'ens': ['ret>=n']},
    'plain': {},
}

RENDERED_CLAUSES = {
    'head': {'req': ['(a < 9) && (b < 8)'], 'ens': ['ret < 9']},
    'range': {'req': ['0 <= a < b <= s.len', 's[a] in (1, 2)'], 'ens': ['ret < 9']},
    'limit': {'req': ['(s != "))") && (s.len > 0)'], 'ens': ['ret']},
    'generic': {'req': ['n < 9']},
    'Limit.clip': {'req': ['n > value']},
    'body': {'req': ['n > 0'], 'ens': ['ret >= n']},
    'plain': {},
}


def run(compiler, source, *flags):
    proc = subprocess.run([compiler, 'sigs', '--pub', '--no-std', *flags, source],
                          cwd=source.parent, capture_output=True, text=True, timeout=20)
    if proc.returncode or proc.stderr:
        raise AssertionError((compiler, flags, proc))
    return proc.stdout


def verify(compiler, source, expected, *flags, module=None, generic_names=None):
    modules = json.loads(run(compiler, source, '--json', *flags))['modules']
    [row] = [m for m in modules if m['name'] == (module or source.stem)]
    declarations = {f['name']: f for group in ('fns', 'externs') for f in row.get(group, ())}
    text = run(compiler, source, *flags).splitlines()
    names = generic_names or {}
    for name, clauses in expected.items():
        actual = {key: val for key, val in declarations[name].items() if key in ('req', 'ens')}
        if actual != clauses:
            raise AssertionError((compiler, name, clauses, actual))
        title = names.get(name, name)
        rows = [row for row in text if row.removeprefix('extern ').startswith((title + '(', title + '<'))]
        if len(rows) != 1:
            raise AssertionError((compiler, name, rows))
        if clauses:
            tail = ''.join(f' {key} {value}' for key in ('req', 'ens') for value in clauses.get(key, ()))
            if not rows[0].endswith(tail):
                raise AssertionError((compiler, name, tail, rows[0]))
        elif ' req ' in rows[0] or ' ens ' in rows[0]:
            raise AssertionError((compiler, name, rows[0]))
    print(f'{compiler.name}: {len(expected)} text and JSON signature rows')


def verify_specializations(qqc, root):
    source = root / 'main.qq'
    source.write_text('''import tags
main() uint:
 left=tags.Tag<uint>.Some(3)
 right=tags.Tag<u8>.Some(u8(2))
 left.cap(3) + right.cap(4)
''', encoding='utf-8')
    (root / 'tags.qq').write_text('''enum Tag<T>: Some(T), End
Tag<T>.cap(n uint) uint req ( n < 9 ) ens ((ret < 9)): n
''', encoding='utf-8')
    clauses = {'req': ['( n < 9 )'], 'ens': ['((ret < 9))']}
    expected = dict.fromkeys(('Tag.cap', 'Tag$u64.cap', 'Tag$u8.cap'), clauses)
    verify(qqc, source, expected, module='tags', generic_names={'Tag.cap': 'Tag<T>.cap'})


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qqc', type=Path, required=True)
    parser.add_argument('--qq', type=Path, required=True)
    parser.add_argument('--std', type=Path, default=Path('std'))
    args = parser.parse_args()
    os.environ['QQ_STD'] = str(args.std.resolve())
    os.environ['QQ_NO_CACHE'] = '1'
    with tempfile.TemporaryDirectory(prefix='qq_sigs_contracts_') as tmp:
        source = Path(tmp) / 'clauses.qq'
        source.write_text(SOURCE, encoding='utf-8')
        verify(args.qqc.resolve(), source, SOURCE_CLAUSES, '--no-deps')
        verify(args.qq.resolve(), source, RENDERED_CLAUSES, '--no-deps')
        verify_specializations(args.qqc.resolve(), source.parent)


if __name__ == '__main__':
    main()
