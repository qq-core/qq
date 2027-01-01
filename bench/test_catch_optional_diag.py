#!/usr/bin/env python3
"""Check the diagnostic and executable repairs for a nonoptional catch."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
CONDITIONS = """mut closed uint = 0
struct Ticket: id uint
Ticket.close() uses state: closed += id

next(i uint) Ticket!end|stop:
 if i > 1: fail end
 Ticket{i + 1}

read(i uint) uint!bad|end|empty:
 if i == 1: fail bad
 if i == 2: fail end
 if i == 3: fail empty
 0

probe(i uint) uint!end:
 if value = read(i) !bad: none !empty: 0:
  return value + 1
 0

flag() bool!bad: false

main() uint uses state:
 if b = flag() !_: none:
  if b: return 1
 else: return 2
 if (probe(0) !end: 9) != 1: return 3
 if (probe(1) !end: 9) != 0: return 4
 if (probe(2) !end: 9) != 9: return 5
 if (probe(3) !end: 9) != 1: return 8
 i uint = 0
 while t = next(i) !end|stop: none:
  if t.id != i + 1 || i > 1: return 6
  i += 1
 if i != 2 || closed != 3: return 7
 0
"""
ITEM = "struct Item: n uint\nget() Item!bad: fail bad\n"
BIND = "main() uint:\n if item = get() !_: FALLBACK:\n  return item.n\n 0\n"
CONDITION = "condition binding requires an optional or non-floating scalar"
BIND_CAUGHT = "catch yields '{}'. Use a plain assignment for the result"
OPEN = """import std/fs

can_open(path str) bool uses io:
 if f = fs.open(path) !_: { return false }:
  f.close()
  return true
 return false

main() uint uses io:
 if !can_open("main.qq"): return 1
 if can_open("missing"): return 2
 0
"""
REPAIR = """import std/fs

listing(path str) ?fs.DirList uses io alloc:
 fs.list_dir(path) catch return none

direct(path str) uint uses io alloc:
 d = fs.list_dir(path) catch return 7
 d.len()

main() uint uses io alloc:
 if d = listing("present"):
  if d.len() != 0: return 1
 else: return 2
 if listing("missing") != none: return 3
 if direct("missing") != 7 || direct("present") != 0: return 4
 if d = fs.list_dir("present") !_: none:
  if d.len() != 0: return 5
 else: return 6
 if d = fs.list_dir("missing") !_: none: return 7
 0
"""


def check(tool, work):
    source = work / 'main.qq'
    settings = {'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1'}

    def run(text, *args):
        source.write_text(text, encoding='utf-8')
        return subprocess.run([tool, *args, source.name], cwd=work, env=settings,
                              capture_output=True, text=True, timeout=30)

    def errors(text):
        report = run(text, 'check', '--json')
        assert report.returncode == 1 and not report.stderr, report
        result = json.loads(report.stdout)
        assert result['ok'] is False, result
        for row in result['errors']:
            row.pop('level', None)
        return result['errors']

    def diagnose(text, ty, line, col, origin_line, origin_col):
        msg = f"catch arm must yield '{ty}' or exit (use 'return none' in a function returning an optional)"
        reason = 'success type comes from this call'
        origin = dict(file=source.name, line=origin_line, col=origin_col, reason=reason, chain=[])
        rows = errors(text)
        assert rows == [dict(code='E116', file=source.name, line=line, col=col, msg=msg, origin=origin)], rows
        plain = run(text, 'check')
        assert plain.returncode == 1, plain
        out = plain.stderr + plain.stdout
        assert f'{source.name}:{line}:{col}: error[E116]: {msg}' in out, out
        assert f'{source.name}:{origin_line}:{origin_col}: note: {reason}' in out, out
        compact = run(text, 'check', '--compact')
        assert compact.returncode == 1, compact
        assert (compact.stdout + compact.stderr).strip() == (
            f'{source.name}:{line}:{col} E116 {msg} (origin at {origin_line}:{origin_col})'
        ), compact

    diagnose('miss() f32!bad: fail bad\nf(x ? ?f32) ?f32: x??(miss() catch {bad:none})\n', 'f32', 2, 41, 2, 23)
    diagnose(ITEM + 'main() uint:\n item = get() !_: none\n item.n\n', 'Item', 4, 19, 4, 9)
    for fallback, message in (
        ('Item{9}', CONDITION),
        ('{ return 0; none }', BIND_CAUGHT.format('Item')),
        ('{ assert(false); none }', BIND_CAUGHT.format('Item')),
    ):
        rows = errors(ITEM + BIND.replace('FALLBACK', fallback))
        assert [(r['code'], r['msg']) for r in rows] == [('E116', message)], rows
    rows = errors(ITEM + BIND.replace('FALLBACK', 'missing'))
    assert [r['code'] for r in rows] == ['E108', 'E116'] and rows[-1]['msg'] == CONDITION, rows
    rows = errors('poke(n uint) !bad: fail bad\nmain() uint:\n if x=poke("oops") !_: none:\n  return 1\n 0\n')
    assert [(r['code'], r['line'], r['col'], r['msg']) for r in rows] == [
        ('E116', 3, 12, "argument 1 of 'poke' expects 'uint', got 'str'"), ('E116', 3, 7, CONDITION),
    ], rows
    for text in (
        'get() ?uint!bad: fail bad\nmain() uint: (get() catch none) ?? 0\n',
        ITEM + 'main() uint:\n _ = get() !_: none\n 0\n',
    ):
        report = run(text, 'check', '--json')
        assert report.returncode == 0 and json.loads(report.stdout) == {'ok': True}, report
    (work / 'present').mkdir(exist_ok=True)
    for program in (CONDITIONS, REPAIR):
        report = run(program, 'check', '--json', '--safety-cfg-cutover')
        if report.returncode or not json.loads(report.stdout)['ok']:
            raise AssertionError(report)
        execution = run(program, 'run', '-t', 'interp')
        if execution.returncode:
            raise AssertionError(execution)
    check_exiting_condition(run)
    check_tuple_catch(run)


def check_exiting_condition(run):
    msg = BIND_CAUGHT.format('File')
    row = dict(level='error', code='E116', file='main.qq', line=4, col=9, msg=msg)
    for flags in ((), ('--safety-cfg-cutover',)):
        report = run(OPEN, 'check', '--json', *flags)
        assert report.returncode == 1 and not report.stderr, report
        assert json.loads(report.stdout)['errors'] == [row], report
        compact = run(OPEN, 'check', '--compact', *flags)
        assert compact.returncode == 1, compact
        assert (compact.stdout + compact.stderr).strip() == f'main.qq:4:9 E116 {msg}', compact
    repaired = OPEN.replace(
        ' if f = fs.open(path) !_: { return false }:\n  f.close()\n  return true\n return false',
        ' f = fs.open(path) !_: { return false }\n f.close()\n true',
    )
    assert repaired != OPEN
    execution = run(repaired, 'run', '-t', 'interp')
    assert execution.returncode == 0, execution


def check_tuple_catch(run):
    pair = '_pair() (bool,bool)!bad: fail bad\nmain(): '
    bad = pair + '_,_ = _pair() !bad: assert(true)\n'
    msg = ("catch arm must yield a value of type '(bool, bool)' or exit. "
           "Use '_ =' to discard the whole result")
    row = dict(level='error', code='E116', file='main.qq', line=2, col=29, msg=msg)
    for flags in ((), ('--safety-cfg-cutover',)):
        report = run(bad, 'check', '--json', *flags)
        assert report.returncode == 1 and not report.stderr, report
        data = json.loads(report.stdout)
        assert data['errors'] == [row], data
        for body, codes in (
            ('_ = _pair() !bad: assert(true)', []),
            ('_,_ = _pair() !bad: (false,false)', []),
            ('_,_ = _pair()', ['E112']),
            ('_,_,_ = _pair() !bad: (false,false)', ['E116']),
        ):
            report = run(pair + body + '\n', 'check', '--json', *flags)
            data = json.loads(report.stdout)
            assert report.returncode == bool(codes) and not report.stderr, report
            assert [e['code'] for e in data.get('errors', [])] == codes, data
            if body.startswith('_,_,_'):
                assert data['errors'][0]['msg'] == 'tuple has 2 values but 3 bindings. Remove extra bindings', data
        compact = run(bad, 'check', '--compact', *flags)
        assert compact.returncode == 1 and (compact.stdout + compact.stderr).strip() == f'main.qq:2:29 E116 {msg}', compact


if __name__ == '__main__':
    if not __debug__:
        raise SystemExit('test_catch_optional_diag.py requires Python assertions. Run without -O.')
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path)
    options = parser.parse_args()
    tools = [str(p.resolve()) for p in (options.qq, options.qqc) if p]
    with tempfile.TemporaryDirectory(prefix='qq-catch-optional-') as td:
        for tool in tools:
            check(tool, Path(td))
    print(f'Catch optional diagnostics and repairs passed on {len(tools)} compiler(s)')
