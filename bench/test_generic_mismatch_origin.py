#!/usr/bin/env python3
"""Check generic signature mismatch origins in both compiler stages."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
REASON = 'generic function instantiated here'
MESSAGE = "type mismatch: expected 'bool', got 'uint'"
AS_FLAG = '_as_flag<T>(v T) bool: v\n'
SETTINGS = {'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1'}


def row(line, col, msg=MESSAGE, call=None, file='main.qq'):
    error = dict(level='error', code='E116', file=file, line=line, col=col, msg=msg)
    if call:
        error['origin'] = dict(file='main.qq', line=call[0], col=call[1], reason=REASON, chain=[])
    return error


def require(condition, details):
    if not condition:
        raise AssertionError(details)


def check(work, tools):
    source = work / 'main.qq'
    (work / 'library.qq').write_text('flag<T>(v T) bool: v\n', encoding='utf-8')

    def run(tool, mode, *flags):
        result = subprocess.run([tool, 'check', *mode, *flags, source.name], cwd=work,
                                env=SETTINGS, capture_output=True, text=True, timeout=25)
        return result

    def expect(program, *wanted, plain=False):
        source.write_text(program, encoding='utf-8')
        for tool in tools:
            for mode in ((), ('--safety-cfg-cutover',)):
                result = run(tool, mode, '--json')
                require(result.returncode == bool(wanted) and not result.stderr, (tool, mode, result))
                data = json.loads(result.stdout)
                require(data['ok'] is (not wanted), (tool, mode, data))
                rows = data.get('errors', [])
                require(rows == list(wanted), (tool, mode, program, rows, wanted))
                if plain:
                    result = run(tool, mode)
                    require(result.returncode == 1, (tool, mode, result))
                    output = result.stdout + result.stderr
                    for actual in rows:
                        at = f"{actual['file']}:{actual['line']}:{actual['col']}"
                        require(f"{at}: error[E116]: {actual['msg']}" in output, output)
                        origin = actual['origin']
                        at = f"{origin['file']}:{origin['line']}:{origin['col']}"
                        require(f"{at}: note: {REASON}" in output, output)
                    compact = run(tool, mode, '--compact')
                    require(compact.returncode == 1, (tool, mode, compact))
                    output = compact.stdout + compact.stderr
                    for actual in rows:
                        origin = actual['origin']
                        origin_at = f"{origin['line']}:{origin['col']}"
                        if origin['file'] != actual['file']:
                            origin_at = f"{origin['file']}:{origin_at}"
                        expected = f"{actual['line']}:{actual['col']} E116 {actual['msg']} (origin at {origin_at})"
                        require(expected in output, output)

    calls = 'good() bool: _as_flag(false)\nbad_uint() bool: _as_flag(5)\nbad_str() bool: _as_flag("text")\n'
    expect(AS_FLAG + calls, row(1, 24, call=(3, 18)),
           row(1, 24, MESSAGE.replace("'uint'", "'str'"), (4, 17)), plain=True)
    expect(AS_FLAG + calls.replace('_as_flag(5)', '_as_flag(true)').replace('_as_flag("text")', '_as_flag(false)'))
    expect(AS_FLAG + '_wrap<T>(v T) bool: _as_flag(v)\nmain() uint: if _wrap(5): 1 else: 0\n',
           row(1, 24, call=(3, 17)))
    expect('import library\nmain() uint: if library.flag(5): 1 else: 0\n',
           row(1, 20, call=(2, 17), file='library.qq'), plain=True)
    expect('_consume(v bool): _=v\n_as_flag<T>(v T): _consume(v)\nmain() uint:\n _as_flag(5)\n 0\n',
           row(2, 28, "argument 1 of '_consume' expects 'bool', got 'uint'", (4, 2)))
    expect('struct Box<T>: v T\nBox<T>._as_flag(v T) bool: v\nmain() uint:\n b=Box<uint>{5}\n if b._as_flag(5): 1 else: 0\n',
           row(2, 28, call=(5, 5)))
    expect('struct Box<T>: v T\n_as_flag<T>(v *Box<T>) bool: v\nmain() uint:\n b=Box<uint>{5}\n if _as_flag(&b): 1 else: 0\n',
           row(2, 30, MESSAGE.replace("'uint'", "'*Box<uint>'"), (5, 5)))

    # An existing origin takes precedence over the generic call.
    zero = row(3, 10, "type mismatch: expected 'uint', got 'int' (check 'v >= 0' before 'v as uint')")
    zero['origin'] = dict(file='main.qq', line=2, col=2, reason="local inferred as 'uint' from this zero initializer", chain=[])
    expect('_probe<T>(v T, yes bool):\n n=0\n if yes: n=v\n _=n\nmain() uint:\n _probe(-1, true)\n 0\n', zero)

    # These expressions resolve to concrete uint while T also happens to be uint.
    expect('_as_flag<T>(v T, fixed uint) bool: fixed\nmain() uint: if _as_flag(5, 9): 1 else: 0\n', row(1, 36))
    main = 'main() uint: if _as_flag(5): 1 else: 0\n'
    expect('_as_flag<T>(v T) bool:\n v uint = 9\n v\n' + main, row(3, 2))
    branch = '_as_flag<T>(v T) bool:\n if true: true\n'
    expect(branch + ' else: v\n' + main, row(3, 8, call=(4, 17)))
    expect(branch + ' else:\n  v uint = 9\n  v\n' + main, row(5, 3))

    # The expected type can depend on a generic annotation even when the operand does not.
    choose = '_choose<T>(v T) T: false\n'
    choose_uint = 'main() uint: _choose(5)\n'
    result_msg = "type mismatch: expected 'uint', got 'bool'"
    expect(choose + choose_uint, row(1, 20, result_msg, (2, 14)), plain=True)
    expect('_choose<T>(v T) T:\n return false\n' + choose_uint, row(2, 9, result_msg, (3, 14)))
    expect(choose + '_wrap<T>(v T) T: _choose(v)\nmain() uint: _wrap(5)\n',
           row(1, 20, result_msg, (3, 14)))
    expect('_choose<T>(v T) ?T: false\nmain() uint: _choose(5) ?? 0\n',
           row(1, 21, result_msg.replace("'uint'", "'?uint'"), (2, 14)))
    expect('_choose<T>(v T) T:\n if true: false else: false\n' + choose_uint,
           row(2, 2, result_msg, (3, 14)))
    expect('struct Box<T>: v T\nBox<T>._choose() T: false\nmain() uint:\n b=Box<uint>{5}\n b._choose()\n',
           row(2, 21, result_msg, (5, 2)))
    expect('iface Meter: size() uint\n_choose<T>(v T) T:\n return false\nmeter(v Meter) Meter: _choose(v)\n',
           row(3, 9, result_msg.replace("'uint'", "'Meter'"), (4, 23)))
    expect(choose + 'main() uint: if _choose(true): 1 else: 0\n')

    # Interface compatibility can be checked before the final result check.
    iface = 'iface Meter: size() uint\n'
    take = '_take(v Meter): _=v\n'
    iface_msg = "type mismatch: expected 'Meter', got 'uint'"
    expect(iface + take + '_convert<T>(v T): _take(v)\nmain() uint:\n _convert(5)\n 0\n',
           row(3, 25, "argument 1 of '_take' expects 'Meter', got 'uint'", (5, 2)))
    expect(iface + '_convert<T>(v T, original Meter):\n m Meter = original\n m = v\n _=m\n'
           'meter(v Meter): _convert(5, v)\n', row(4, 2, iface_msg, (6, 17)))
    expect(iface + '_convert<T>(v T) Meter: v\nmeter(v Meter) Meter: _convert(5)\n',
           row(2, 25, iface_msg, (3, 23)))
    expect(iface + choose + 'meter(v Meter) Meter: _choose(v)\n',
           row(2, 20, result_msg.replace("'uint'", "'Meter'"), (3, 23)), plain=True)
    expect(iface + '_choose<T>(v T) ?T: false\nmeter(v Meter) ?Meter: _choose(v)\n',
           row(2, 21, result_msg.replace("'uint'", "'?Meter'"), (3, 24)))

    # Fixed interface annotations and unrelated operands do not depend on the result type.
    expect(iface + '_choose<T>(v T) Meter: false\nmeter(v Meter) Meter: _choose(v)\n',
           row(2, 24, result_msg.replace("'uint'", "'Meter'")))
    expect(iface + take + '_choose<T>(v T) T:\n _take(false)\n v\nmeter(v Meter) Meter: _choose(v)\n',
           row(4, 8, "argument 1 of '_take' expects 'Meter', got 'bool'"))
    counter = iface + 'struct Counter: n uint\nCounter.size() uint: self.n\n'
    expect(counter + take + '_convert<T>(v T): _take(v)\nmain() uint:\n _convert(Counter{5})\n 0\n',
           row(5, 25, "cannot coerce 'Counter' to interface 'Meter' (pass '&v' for a '*Counter')"))
    expect(counter + '_convert<T>(v T) Meter: v\nmain() uint:\n x = Counter{5}\n _convert(&x).size()\n')

    # Only the expected result type is generic. Fixed signatures and arguments keep their errors.
    expect('_choose<T>(v T) uint: false\n' + choose_uint, row(1, 23, result_msg))
    expect('_consume(v uint): _=v\n_choose<T>(v T) T:\n _consume(false)\n v\n' + choose_uint,
           row(3, 11, "argument 1 of '_consume' expects 'uint', got 'bool'"))
    expect('_choose<T>(v T) T:\n nest fn() uint = || {\n  return false\n }\n _=nest\n v\n' + choose_uint,
           row(3, 10, result_msg))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--qqc', type=Path, default=ROOT / 'target/release/qqc')
    cli.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    args = cli.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-generic-origin-') as td:
        check(Path(td), [args.qqc.resolve(), args.qq.resolve()])
    print('PASS generic signature mismatch origins in Stage 0 and Selfhost')
