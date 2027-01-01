#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact member documentation and missing receiver hints."""

import argparse
from pathlib import Path
import tempfile

from seed_fixture import seed_copy
from test_introspection import run


SOURCE = '''/// A consumer for accepted tickets.
iface Sink:
 /// Return true only after the ticket is durably written.
 ///
 /// False leaves the ticket with the caller.
 write(ticket uint) bool uses io
 _reset() uint

/// Status of a ticket submission.
enum Outcome<T>:
 /// The caller may retry after this many milliseconds.
 Busy(retry_after_ms: uint, last: T)
 /// A carryover accepted by the remote service.
 _Accepted
 Ok

Outcome<T>.ready() bool: true
Outcome<T>.retry() bool: true
Outcome<T>._inspect() bool: true
pkg Outcome<T>.reserve() bool: true
Outcome<T>.qq() bool: true

/// Transfer status.
enum Transfer: Busy
Transfer.retry() bool: true

pkg enum Restricted: Visible
Restricted.ready() bool: false
iface _PrivateSink: write() uint
enum _PrivateOutcome: Ok

struct Ticket:
 /// Milliseconds since the first submission.
 age uint
'''


def check(qq, qqc, root):
    seed = seed_copy(root, qqc, forward_to=qq)
    sdk = root / 'std'
    sdk.mkdir()
    (sdk / 'ticket.qq').write_text(SOURCE, encoding='utf-8')
    (sdk / 'facade.qq').write_text('pub import std/ticket: Outcome, Sink\n', encoding='utf-8')
    prefix = 'std/ticket.'
    cards = {
        'Sink.write': (
            'Signature: Sink.write(ticket uint) bool uses io\n'
            'Effects: io\n'
            'Documentation: Return true only after the ticket is durably written.\n'
            '\nFalse leaves the ticket with the caller.\n\n'
        ),
        'Outcome.Busy': (
            'Signature: Outcome<T>.Busy(retry_after_ms uint, last T)\n'
            'Documentation: The caller may retry after this many milliseconds.\n\n'
        ),
        'Outcome._Accepted': (
            'Signature: Outcome<T>._Accepted\n'
            'Documentation: A carryover accepted by the remote service.\n\n'
        ),
        'Outcome.Ok': 'Signature: Outcome<T>.Ok\n\n',
        'Transfer.Busy': 'Signature: Transfer.Busy\n\n',
        'Outcome.ready': (
            'Signature: Outcome<T>.ready() bool\n'
            'Check the call with qq check before using a const *Outcome receiver.\n\n'
        ),
        'Ticket.age': (
            'Signature: Ticket.age uint\n'
            'Documentation: Milliseconds since the first submission.\n\n'
        ),
    }
    cards['Outcome<uint>.Busy'] = cards['Outcome.Busy']
    batch = ('Outcome<uint>.Busy', 'Sink.write', 'Outcome.ready', 'Ticket.age', 'Transfer.Busy')
    for compiler in (qq, seed):
        for symbol, card in cards.items():
            result = run(compiler, sdk, 'doc', prefix + symbol)
            if (result.returncode, result.stdout, result.stderr) != (0, card, ''):
                raise AssertionError((symbol, card, result))
        queries = [prefix + symbol for symbol in batch]
        expected = ''.join(prefix + symbol + '\n' + cards[symbol] for symbol in batch)
        for flags in ((), ('--compact',)):
            result = run(compiler, sdk, 'doc', *flags, *queries)
            if (result.returncode, result.stdout, result.stderr) != (0, expected, ''):
                raise AssertionError((expected, result))
            for missing in ('Sink._reset', 'Sink.unknown', '_PrivateSink.write',
                            '_PrivateOutcome.Ok', 'Restricted.Visible', 'Outcome.Missing'):
                query = prefix + missing
                result = run(compiler, sdk, 'doc', *flags, *queries, query)
                error = f'qq doc: public symbol not found: {query}\n'
                if (result.returncode, result.stdout, result.stderr) != (2, expected, error):
                    raise AssertionError((query, result))
        check_owner_hints(compiler, sdk, cards)


def check_owner_hints(compiler, sdk, cards):
    std = Path(__file__).resolve().parents[1] / 'std'
    for directory, module, name, target, card in (
        (std, 'net', 'accept', 'TcpListener.accept', 'Signature: TcpListener.accept()'),
        (sdk, 'ticket', 'ready', 'Outcome.ready', cards['Outcome.ready']),
        (sdk, 'facade', 'ready', 'Outcome.ready', cards['Outcome.ready']),
        (sdk, 'facade', 'write', 'Sink.write', cards['Sink.write']),
    ):
        query = f'std/{module}.{name}'
        selector = f'std/{module}.{target}'
        for flags in ((), ('--compact',)):
            missed = run(compiler, directory, 'doc', *flags, query)
            error = f'qq doc: public symbol not found: {query}\nDid you mean {selector}?\n'
            if (missed.returncode, missed.stdout, missed.stderr) != (2, '', error):
                raise AssertionError((query, flags, missed))
            result = run(compiler, directory, 'doc', *flags, selector)
            if result.returncode != 0 or result.stderr or not result.stdout.startswith(card):
                raise AssertionError((selector, flags, result))

    # Only unique public methods get a receiver hint. Each hint must parse as a symbol.
    for name in ('retry', 'age', 'Busy', 'inspect', 'reserve', 'reset', 'raedy', 'qq<T>'):
        query = 'std/ticket.' + name
        missed = run(compiler, sdk, 'doc', query)
        error = f'qq doc: public symbol not found: {query}\n'
        if (missed.returncode, missed.stdout, missed.stderr) != (2, '', error):
            raise AssertionError((query, missed))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'qqc'):
        parser.add_argument(f'--{flag}', type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-members-') as temp:
        check(args.qq, args.qqc, Path(temp).resolve())
    print('Exact member documentation checks passed')
