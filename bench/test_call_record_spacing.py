#!/usr/bin/env python3
"""Check that a split record argument gets one exact whitespace edit."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
RECORD = 'struct Node:\n a uint\n b bool\n'
DECLS = RECORD + '''
record(n Node) uint: n.a
pair(x uint, n Node) uint: x+n.a
maybe(n ?Node) uint: (n ?? Node{a=0}).a
'''
MSG = "remove whitespace before '{' in this record literal"


def check(work, compilers):
    path = work / 'main.qq'
    (work / 'model.qq').write_text(RECORD, encoding='utf-8')
    (work / 'facade.qq').write_text('pub import model: Node\n', encoding='utf-8')
    (work / 'functions.qq').write_text('Node() uint: 5\n', encoding='utf-8')

    def run(compiler, *args, status=1):
        proc = subprocess.run([compiler, *args, path.name], cwd=work,
                              env={'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1'},
                              capture_output=True, text=True, timeout=20)
        assert proc.returncode == status, (compiler, args, proc)
        return proc

    def report(compiler, *args, status=1):
        proc = run(compiler, 'check', '--json', *args, status=status)
        assert not proc.stderr, proc
        data = json.loads(proc.stdout)
        for row in data.get('errors', []):
            row.pop('level', None)
        return data

    def repair(marked, gap=' ', status=7, remaining=()):
        a, b = (part.encode() for part in marked.split('@'))
        raw = a + gap.encode() + b
        replacement = a + b
        at = len(a)
        line = a.count(b'\n') + 1
        col = at - a.rfind(b'\n')
        fix = {'line': line, 'p': [at, at + len(gap)], 'old': gap, 'new': ''}
        expected = {'code': 'E111', 'file': path.name, 'line': line, 'col': col, 'msg': MSG, 'fix': fix}
        paired = []
        for compiler in compilers:
            path.write_bytes(raw)
            original = report(compiler)
            err, *rest = original['errors']
            assert err == expected, (compiler, err, expected)
            assert tuple(row['code'] for row in rest) == remaining, (compiler, rest)
            plain = run(compiler, 'check')
            assert f'{path.name}:{line}:{col}: error[E111]: {MSG}' in plain.stderr, plain
            preview = report(compiler, '--fix', '--dry-run')
            edit, = preview['edits']
            assert preview['errors'] == original['errors'] and preview['fixed'] == 1, preview
            assert edit == {'file': path.name, 'p': fix['p'], 's': ''}, edit
            assert path.read_bytes() == raw
            applied = report(compiler, '--fix', '--atomic', status=int(bool(remaining)))
            if remaining:
                assert applied == original and path.read_bytes() == raw, applied
            else:
                assert applied == {'ok': True, 'fixed': 1} and path.read_bytes() == replacement, applied
                result = run(compiler, 'run', '-t', 'interp', status=status)
                assert not result.stdout and not result.stderr, result
            paired.append(original)
        assert paired == [paired[0]] * len(compilers), paired

    repair('import std/vec\n\n' + RECORD + '''
main() uint uses alloc:
 use v = vec.new<Node>()
 v.push(Node@{a: 1, b: true})
 v.len
''', status=1)
    repair('// café\n' + DECLS + '\nmain() uint: record(n=Node@{a=7,b=true})\n', '\t ')
    repair('import model\n\nrecord(n model.Node) uint: n.a\nmain() uint: record(model.Node@{a=7})\n')
    repair('import facade as api\n\nrecord(n api.Node) uint: n.a\nmain() uint: record(api.Node@{a=7})\n')
    repair(DECLS + '\nmain() uint: maybe(Node@{a=7})\n')
    repair(DECLS + '\nmain() uint: pair(x=1,n=Node@{a=6})\n')
    repair(DECLS + '\nmain() uint: record(Node@{a=bad})\n', remaining=('E108',))
    repair(DECLS + '\nmain() uint: pair(bad, Node@{a=7})\n', remaining=('E108',))
    repair(DECLS + '\nmain() uint: pair(n=Node{a=1}, n=Node@{a=7})\n', remaining=('E121',))

    path.write_text(DECLS + '\nmain() uint:\n Node=4\n pair(Node {a=3})\n', encoding='utf-8')
    for compiler in compilers:
        assert report(compiler, status=0) == {'ok': True}
        run(compiler, 'run', '-t', 'interp', status=7)

    for source in (
        DECLS + '\nmain() uint: record(Node, {a=7})\n',
        DECLS + '\nmain() uint: record(Node .{a=7})\n',
        DECLS + '\nmain() uint: record((Node) {a=7})\n',
        DECLS + '\nmain() uint: record(Node ({a=7}))\n',
        DECLS + '\nmain() uint: record(Node\n {a=7})\n',
        DECLS + '\nmain() uint:\n Node=4\n record(Node {a=7})\n',
        DECLS + '\nstruct Other: a uint\nmain() uint: record(Other {a=7})\n',
        'import model\n\nrecord(n model.Node) uint: n.a\nmain() uint: record(Node {a=7})\n',
        'import functions.*\n\n' + DECLS + '\nmain() uint: record(Node {a=7})\n',
        'import model\n\nstruct Shadow: Node uint\nrecord(n model.Node) uint: n.a\n'
        'main() uint:\n model=Shadow{Node=0}\n record(model.Node {a=7})\n',
        'import model as Alias\n\nenum Alias: Node\nrecord(n Alias.Node) uint: n.a\nmain() uint: record(Alias.Node {a=7})\n',
    ):
        path.write_text(source, encoding='utf-8')
        for compiler in compilers:
            errors = report(compiler)['errors']
            assert errors and all('fix' not in e and e['msg'] != MSG for e in errors), (compiler, source, errors)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path)
    args = parser.parse_args()
    tools = [str(binary.resolve()) for binary in (args.qq, args.qqc) if binary]
    with tempfile.TemporaryDirectory(prefix='qq-record-spacing-') as tmp:
        check(Path(tmp), tools)
    print('Call record spacing and its controls passed')
