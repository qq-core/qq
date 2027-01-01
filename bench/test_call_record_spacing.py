#!/usr/bin/env python3
"""Check exact edits for split and merged call arguments."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from test_diag_timeline import require

ROOT = Path(__file__).resolve().parents[1]
RECORD = 'struct Node:\n a uint\n b bool\n'
DECLS = RECORD + '''
record(n Node) uint: n.a
pair(x uint, n Node) uint: x+n.a
maybe(n ?Node) uint: (n ?? Node{a=0}).a
'''
MSG = "remove whitespace before '{' in this record literal"

COMMA = "insert ',' before the next argument. Without it, '&' means bitwise AND"


def check(work, compilers):
    path = work / 'main.qq'
    (work / 'model.qq').write_text(RECORD, encoding='utf-8')
    (work / 'facade.qq').write_text('pub import model: Node\n', encoding='utf-8')
    (work / 'functions.qq').write_text('Node() uint: 5\n', encoding='utf-8')

    def run(compiler, *args, status=1):
        proc = subprocess.run([compiler, *args, path.name], cwd=work,
                              env={'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1'},
                              capture_output=True, text=True, timeout=20)
        require(proc.returncode == status, (compiler, args, proc))
        return proc

    def report(compiler, *args, status=1):
        proc = run(compiler, 'check', '--json', *args, status=status)
        require(not proc.stderr, proc)
        data = json.loads(proc.stdout)
        for row in data.get('errors', []):
            row.pop('level', None)
        return data

    def repair(marked, gap=' ', status=7, remaining=(), new='', msg=MSG):
        a, b = (part.encode() for part in marked.split('@'))
        raw = a + gap.encode() + b
        replacement = a + new.encode() + b
        at = len(a)
        line = a.count(b'\n') + 1
        col = at - a.rfind(b'\n')
        fix = {'line': line, 'p': [at, at + len(gap.encode())], 'old': gap, 'new': new}
        expected = {'code': 'E111', 'file': path.name, 'line': line, 'col': col, 'msg': msg, 'fix': fix}
        paired = []
        for compiler in compilers:
            path.write_bytes(raw)
            original = report(compiler)
            err, *rest = original['errors']
            require(err == expected, (compiler, err, expected))
            require(tuple(row['code'] for row in rest) == remaining, (compiler, rest))
            plain = run(compiler, 'check')
            require(f'{path.name}:{line}:{col}: error[E111]: {msg}' in plain.stderr, plain)
            preview = report(compiler, '--fix', '--dry-run')
            edit, = preview['edits']
            require(preview['errors'] == original['errors'] and preview['fixed'] == 1, preview)
            require(edit == {'file': path.name, 'p': fix['p'], 's': new}, edit)
            require(path.read_bytes() == raw)
            applied = report(compiler, '--fix', '--atomic', status=int(bool(remaining)))
            if remaining:
                require(applied == original and path.read_bytes() == raw, applied)
            else:
                require(applied == {'ok': True, 'fixed': 1} and path.read_bytes() == replacement, applied)
                result = run(compiler, 'run', '-t', 'interp', status=status)
                require(not result.stdout and not result.stderr, result)
            paired.append(original)
        require(paired == [paired[0]] * len(compilers), paired)

    def comma(marked, status=7, remaining=()):
        repair(marked, gap='', status=status, remaining=remaining, new=',', msg=COMMA)

    comma('''import std/vec

take(a uint,b const *vec.Vec<uint>) uint: a+b.len
main() uint uses alloc:
 xs=vec.new<uint>()
 xs.push(1)
 take(
  10@
  &xs
 )
''', status=11)
    pointer = '''struct Box: n uint
take(a uint,b const *Box) uint: a+b.n
change(a uint,b *Box) uint { b.n=a; a }
four() uint: 4
main() uint:
 x=Box{n=3}
 i=4
 '''
    comma(('// café\n' + pointer + 'take(i@ // keep this\n  &x,)\n').replace('\n', '\r\n'))
    comma(pointer + 'take(four()@\n  &x)\n')
    comma(pointer + 'take(4@\n  &x) + missing\n', remaining=('E108',))

    # Two specializations of a single call still need just one edit.
    comma('''struct Box: n uint
take(a uint,b const *Box) uint: a+b.n
probe<T>(x Box,t T) uint: take(4@
 &x)
main() uint: probe(Box{n=0},1)+probe(Box{n=1},true)
''', status=9)
    repair('''struct Box: n uint
take(b Box) uint: b.n
probe<T>(t T) uint: take(Box@{n=4})
main() uint: probe(1)+probe(true)
''', status=8)

    comma('''struct Box: n uint,m uint
take(a uint,b const *Box) uint: a+b.n
probe(x Box) uint:
 total=0
 for f in Box.fields:
  total+=take(4@
   &x)
 total
main() uint: probe(Box{n=2,m=3})
''', status=12)

    # Even the second specialization needs the inner error to suppress a follow-on operator error.
    nested = b'''struct Box: n uint
take(a uint,b const *Box) uint: a+b.n
probe<T>(x Box,t T) uint: take(take(4
 &x)
 &x)
main() uint: probe(Box{n=0},1)+probe(Box{n=1},true)
'''
    for compiler in compilers:
        path.write_bytes(nested)
        original = report(compiler)
        rows = original['errors']
        require(all(e['code'] == 'E111' for e in rows) and any('fix' not in e for e in rows), rows)
        require([e['fix']['new'] for e in rows if 'fix' in e] == [','], rows)
        require(report(compiler, '--fix', '--atomic') == original and path.read_bytes() == nested, rows)

    # A repeated inner correction must still count against the outer call.
    path.write_bytes(b"""struct Box: n uint
get(b Box) uint: b.n
take(c,a uint,b const *Box) uint: c+a+b.n
probe<T>(x Box,t T) uint: take(get(Box {n=4}),4
 &x)
main() uint: probe(Box{n=0},1)+probe(Box{n=1},true)
""")
    for compiler in compilers:
        errors = report(compiler)['errors']
        require([e['fix']['new'] for e in errors if 'fix' in e] == [''], errors)
        require(sum(e['code'] == 'E116' for e in errors) == 2, errors)

    # The second receiver accepts 4 & 3. A comma would silently change its result.
    explicit = b"""struct Box: n uint
struct A: n uint
struct B: n uint
A.take(a uint,b const *Box) uint: a+b.n
B.take(a uint,b ?const *uint=none) uint: a
probe<T,U>(r T,x U) uint: r.take(4
 &x)
main() uint: probe(A{n=0},Box{n=1})+probe(B{n=0},3)
"""
    implicit = b"""struct Box: n uint
struct A: n uint
A.take(a uint,b const *Box) uint: a+b.n
A.probe<T>(x Box,t T) uint: take(4
 &x)
main() uint: A{n=0}.probe(Box{n=1},true)
"""
    # The generated invocation of an owned closure is still an indirect call.
    owned = b"""struct Box: n uint
main() uint:
 x=Box{n=3}
 take=move |a uint,b const *Box| { a+b.n }
 take(4
  &x)
"""
    for raw in (explicit, implicit, owned):
        for compiler in compilers:
            path.write_bytes(raw)
            errors = report(compiler, '--fix', '--atomic')['errors']
            require([e['code'] for e in errors] == ['E111', 'E116'], errors)
            require(not any('fix' in e for e in errors) and path.read_bytes() == raw, errors)

    limit = pointer.replace('take(a uint', 'take(a byte')
    comma(limit + 'take(255@\n  &x)-251\n')
    path.write_text(limit + 'take(256\n  &x)\n', encoding='utf-8')
    for compiler in compilers:
        errors = report(compiler)['errors']
        require([e['code'] for e in errors] == ['E111', 'E116'], (compiler, errors))
        require("out of range" in errors[1]['msg'] and not any('fix' in e for e in errors), errors)

    for call, codes in (
        ('for y in [x]: return change(4\n  &y)\n 0', ['E111', 'E116']),
        ('take(4 &x)', ['E111', 'E116']),
        ('take((4\n  &x))', ['E111', 'E116']),
        ('take(4\n  &i)', ['E111']),
        ('take(4\n  &bad)', ['E111', 'E108']),
    ):
        path.write_text(pointer + call + '\n', encoding='utf-8')
        for compiler in compilers:
            errors = report(compiler)['errors']
            require([e['code'] for e in errors] == codes, (compiler, call, errors))
            require(all('fix' not in e and e['msg'] != COMMA for e in errors), (compiler, call, errors))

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
        require(report(compiler, status=0) == {'ok': True})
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
            require(errors and all('fix' not in e and e['msg'] != MSG for e in errors), (compiler, source, errors))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path)
    args = parser.parse_args()
    tools = [str(binary.resolve()) for binary in (args.qq, args.qqc) if binary]
    with tempfile.TemporaryDirectory(prefix='qq-record-spacing-') as tmp:
        check(Path(tmp), tools)
    print('Call record spacing and its controls passed')
