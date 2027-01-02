#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that exact cards report errors from the selected declaration."""

import argparse
import html
import json
import os
from pathlib import Path
import subprocess
import tempfile


def output(qq, sdk, cwd, *args):
    proc = subprocess.run(
        [qq, *args], cwd=cwd, env=dict(os.environ, QQ_STD=str(sdk)),
        capture_output=True, text=True, timeout=20,
    )
    if proc.returncode or proc.stderr:
        raise AssertionError((args, proc))
    return proc.stdout


def doc(qq, sdk, cwd, *symbols):
    return output(qq, sdk, cwd, 'doc', *symbols)


def triggers(card):
    return [line.removeprefix('Error triggers: ') for line in card.splitlines()
            if line.startswith('Error triggers: ')]


def check(qq, std, root):
    sdk = root / 'std'
    sdk.mkdir()
    sources = {
        'faults': 'type PublicErr = missing | skipped | range\ntype Skipped = skipped\n',
        'generic': '''import std/faults as errors
explicit<T>(value T) uint!errors.PublicErr-errors.Skipped: fail missing
!read_from<T>(reader *T) uint: reader.read()?
!plain() uint: fail missing
struct Probe<T>: data T
!Probe.read() uint: fail lost
''',
        '_details': 'pub import std/faults: PublicErr\ntype Internal = retry | offline\n',
        'service': '''import std/faults as errors
import std/_details as detail
type _Local = retry | lost
type _Skip = retry
type Exposed = _Local-_Skip
struct Reader<T>: load fn(T) uint!_Local-_Skip
Reader.read() uint!_Local: fail lost
read_as<T>(v T) uint!errors.PublicErr|_Local-errors.Skipped-_Skip: fail missing
plain() uint!_Local-_Skip: fail lost
keep<T>(v T) uint!Exposed: fail lost
probe<T>(v T) uint!detail.Internal: fail offline
forward() uint!detail.PublicErr: fail range
direct() uint!errors.PublicErr: fail range
plain_cb(f fn() uint!Exposed) uint!tag(fn() uint!Exposed): 0
generic_cb<T>(f fn(T) uint!Exposed) uint!tag(fn() uint!Exposed): 0
callback<T>(f fn(T) uint!_Local) uint!rejected(fn() uint!_Local-_Skip): 0
''',
        'first': '''import std/generic
struct Reader: data uint
Reader.read() uint!left: fail left
call(reader *Reader) uint!left: generic.read_from(reader)?
call_explicit() uint!missing|range: generic.explicit<uint>(1)?
call_probe(reader *generic.Probe<uint>) uint!lost: reader.read()?
''',
        'second': '''import std/generic
struct Reader: data uint
Reader.read() uint!right: fail right
call(reader *Reader) uint!right: generic.read_from(reader)?
''',
    }
    for name, src in sources.items():
        (sdk / f'{name}.qq').write_text(src, encoding='utf-8')

    module = 'std/service'
    read = 'read_as<T>(v T) uint!lost|missing|range'
    method = 'Reader.read() uint!lost|retry'
    examples = {
        'plain': 'plain() uint!lost',
        'read_as': read,
        'Reader': method,
        'Reader.read': method,
        'Reader.load': 'load fn(T) uint!lost',
        'Exposed': 'type Exposed=lost',
        'keep': 'keep<T>(v T) uint!Exposed',
        'probe': 'probe<T>(v T) uint!offline|retry',
        'forward': 'forward() uint!missing|range|skipped',
        'direct': 'direct() uint!errors.PublicErr',
    }
    for name, signature in examples.items():
        card = doc(qq, sdk, root, f'{module}.{name}')
        if signature not in card:
            raise AssertionError((signature, card))
    for flags in ((), ('--html',), ('--all',)):
        text = html.unescape(doc(qq, sdk, root, *flags, module))
        if read not in text or method not in text or '_Local' in text or '_Skip' in text or 'detail.' in text:
            raise AssertionError((flags, text))
    query = doc(qq, sdk, root, '--query', 'read_as', module)
    rows = json.loads(output(qq, sdk, root, 'find', '--json', 'service.read_as'))
    if read not in query or [row['sig'] for row in rows] != [read]:
        raise AssertionError((query, rows))

    payloads = {
        'plain_cb': {'tag': 'fn() uint!lost'},
        'generic_cb': {'tag': 'fn() uint!Exposed'},
        'callback': {'rejected': 'fn() uint!lost'},
    }
    for name, contract in payloads.items():
        row, = json.loads(output(qq, sdk, root, 'find', '--json', f'service.{name}'))
        if row.get('err_payloads') != contract or '_Local' in row['sig']:
            raise AssertionError(row)

    expected = {
        'std/generic.explicit': ['missing, range'],
        'std/generic.read_from': [],
        'std/generic.Probe.read': [],
        'std/generic.plain': ['missing'],
        'std/first.call': ['left'],
        'std/second.call': ['right'],
    }
    singles = {symbol: doc(qq, sdk, root, symbol) for symbol in expected}
    for symbol, card in singles.items():
        assert triggers(card) == expected[symbol], (symbol, card)
    for symbols in (tuple(expected), tuple(reversed(expected))):
        batch = doc(qq, sdk, root, *symbols)
        assert batch == ''.join(f'{symbol}\n{singles[symbol]}' for symbol in symbols), batch

    assert triggers(doc(qq, std, root, 'std/gzip.verify')) == ['badgzip, bomb, crc, read']

    for symbol, receiver, effects in (('std/csv.Reader.next_row', 'Reader', ['Effects: alloc']),
                                      ('std/json.ObjIter.next', 'ObjIter', [])):
        card = doc(qq, std, root, symbol)
        assert [line for line in card.splitlines() if line.startswith('Effects: ')] == effects, card
        note = (f'A const *{receiver} receiver requires the mem effect.\n'
                'A mutable receiver adds no mem requirement on its own. The declared effects still apply.\n')
        assert note in card, card


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-errors-') as temp:
        check(args.qq, args.std, Path(temp))
    print('Exact documentation error trigger checks passed')
