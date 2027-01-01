#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact SDK signatures and declaration effects across instantiations."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from seed_fixture import seed_copy


def check(qq, qqc, sdk, root):
    def run(exe, *args, status=0, std=sdk):
        env = dict(os.environ, QQ_STD=str(std))
        proc = subprocess.run([exe, *args], cwd=root, env=env, capture_output=True, text=True, timeout=20)
        assert proc.returncode == status and not proc.stderr, (args, proc)
        return proc.stdout

    sort = run(qq, 'doc', '--compact', 'std/sort')
    assert 0 <= sort.find('  slice_u64(s []uint)\n') < sort.find('  sort_u64(a *uint, n) uses mem\n'), sort
    bytes_doc = run(qq, 'doc', '--compact', 'std/bytes')
    assert '  read_u16_le(s const []byte, o) uint\n' in bytes_doc, bytes_doc
    assert '  Reader.take(n) const []byte!short\n' in bytes_doc, bytes_doc
    assert 'r_u16_le' in bytes_doc.split() and 'r_u16_le(' not in bytes_doc, bytes_doc
    assert '  r_u16_le(p const *byte, o) uint uses mem\n' in run(qq, 'doc', '--compact', '--all', 'std/bytes')

    wanted = {
        'std/sync.Chan.send': 'sync',
        'std/sync.Chan<uint>.send': 'sync',
        'std/sync.Chan<str.Buf>.send': 'sync',
        'std/vec.Vec<str.Buf>.clear': None,
        'std/sync.Pool.submit': 'mem sync',
        'std/mem.Uninit.take': 'mem',
        'std/vec.zeros': 'alloc',
    }
    singles = {}
    for symbol, effects in wanted.items():
        out = run(qq, 'doc', symbol)
        rows = [line for line in out.splitlines() if line.startswith('Effects: ')]
        assert rows == ([] if effects is None else [f'Effects: {effects}']), out
        singles[symbol] = out
    for symbols in (tuple(wanted), tuple(reversed(wanted))):
        assert run(qq, 'doc', *symbols) == ''.join(f'{symbol}\n{singles[symbol]}' for symbol in symbols), symbols

    send = 'import std/sync\nforward(ch *sync.Chan<uint>) bool{effects}: ch.send(42)\n'
    with_drop = ('import std/sync\nimport std/str\n'
                 'forward(ch *sync.Chan<str.Buf>, val str.Buf) bool{effects}: ch.send(val)\n')
    take = 'import std/mem\nread(slot *mem.Uninit<uint>) uint{effects}: slot.take()\n'
    src = root / 'main.qq'
    for body, allowed, rejected in [(send, 'sync', ''), (with_drop, 'alloc sync', 'sync'), (take, 'mem', '')]:
        for effects, ok in [(allowed, True), (rejected, False)]:
            src.write_text(body.format(effects=f' uses {effects}' if effects else ''), encoding='utf-8')
            for exe in (qqc, qq):
                result = json.loads(run(exe, 'check', '--json', src, status=0 if ok else 1))
                assert result['ok'] == ok, result
                if not ok:
                    assert [row['code'] for row in result['errors']] == ['E105'], result

    def signatures(output):
        return [line.removeprefix('Signature: ') for line in output.splitlines() if line.startswith('Signature: ')]

    real = ('std/cli.Args.get_or', 'std/mem.align', 'std/str.hash')
    real_signatures = ['Args.get_or(name, def str) str', 'align(x, a uint) uint', 'hash(s str) uint']
    custom = root / 'sdk'
    custom.mkdir()
    (custom / 'shape.qq').write_text('struct Shape: value uint\n', encoding='utf-8')
    (custom / 'result.qq').write_text(
        'import shape as kind\n'
        'type Missing = bad\n'
        'inferred(seed uint=2) uses mem req seed>0 ens ret.value==seed: kind.Shape{seed}\n'
        'annotated(seed uint=2) kind.Shape uses mem req seed>0 ens ret.value==seed: kind.Shape{seed}\n'
        'pair(cb OwnedFn() uint, seed uint=2): (cb, seed)\n'
        'fallible(ok bool=true)!Missing uses io:\n if !ok: fail bad\n 7\n'
        'noop(): _=0\n'
        'template<T>(item T): item\n'
        'struct Box: value uint\n'
        'Box.offset(n uint=2): value+n\n'
        'struct Generic<T>: value T\n'
        'Generic<T>.read(): value\n',
        encoding='utf-8',
    )
    names = ('inferred', 'annotated', 'pair', 'fallible', 'noop', 'template', 'Box.offset', 'Generic.read')
    queries = [f'std/result.{name}' for name in names]
    expected = [
        'inferred(seed uint = 2) shape.Shape uses mem req seed > 0 ens ret.value == seed',
        'annotated(seed uint = 2) kind.Shape uses mem req seed > 0 ens ret.value == seed',
        'pair(cb OwnedFn() uint, seed uint = 2) (OwnedFn() uint, uint)',
        'fallible(ok bool = true) uint!Missing uses io',
        'noop()',
        'template<T>(item T)',
        'Box.offset(n uint = 2) uint',
        'Generic<T>.read()',
    ]
    doc_seed = seed_copy(root / 'forwarding', qqc, forward_to=qq)
    generic = ('std/sync.Chan<uint>.send', 'std/sync.Chan<str.Buf>.send', 'std/vec.Vec<str.Buf>.clear')
    note = 'This card shows the generic declaration. Verify call effects with qq check.\n'
    assert note not in singles['std/sync.Chan.send'], singles['std/sync.Chan.send']
    for exe in (qq, doc_seed):
        out = run(exe, 'doc', '--compact', *generic)
        assert out.count(note) == len(generic), (exe, out)
        out = run(exe, 'doc', '--compact', *real)
        assert signatures(out) == real_signatures and note not in out, (exe, out)
        out = run(exe, 'doc', *queries, std=custom)
        assert signatures(out) == expected, (exe, out)
        assert 'Error triggers: bad\n' in out and 'Accepts a const *Box receiver.\n' in out, out
        owner = run(exe, 'doc', 'std/result.Box', std=custom)
        if f'  {expected[6]} [accepts const receiver]\n' not in owner:
            raise AssertionError(owner)

    def nested(value):
        expression = f'0 + {value}'
        for _ in range(23):
            expression = f'0 + ({expression})'
        return expression

    signature = f'deep(seed uint = {nested(137)}) uint req seed >= ({nested(129)})'
    # Separate operator chains fit the parser bound even when their combined tree exceeds it.
    source = f"({'293' + ' as uint' * 250 + ' + 0' * 250})" + ' + 0' * 20
    rendered = '(' * 250 + '293' + ' as uint)' * 250
    for _ in range(269):
        rendered = f'({rendered} + 0)'
    (custom / 'nested.qq').write_text(
        f'{signature}: seed\nleft(seed uint = {source}) uint: seed\n', encoding='utf-8',
    )
    expected_depths = [signature, f'left(seed uint = {rendered} + 0) uint']
    for exe in (qq, doc_seed):
        queries = ('std/nested.deep', 'std/nested.left')
        for flags in ((), ('--compact',)):
            out = run(exe, 'doc', *flags, *queries, std=custom)
            if signatures(out) != expected_depths:
                raise AssertionError(f'{exe} did not preserve the nested expressions with flags {flags}')

    slice_contracts = (
        ('prefix', '(s.len >= 3) && (s[..3].len == 3)'),
        ('suffix', '(s.len >= 3) && (s[3..].len == (s.len - 3))'),
        ('middle', '(s.len >= 3) && (s[1..3].len == 2)'),
        ('entire', 's[..].len == s.len'),
    )
    expected_slices = [f'{name}(s str) uint req {contract}' for name, contract in slice_contracts]
    (custom / 'slices.qq').write_text(''.join(f'{sig}: s.len\n' for sig in expected_slices), encoding='utf-8')
    selectors = [f'std/slices.{name}' for name, _ in slice_contracts]
    for exe in (qq, doc_seed):
        for flags in ((), ('--compact',)):
            out = run(exe, 'doc', *flags, *selectors, std=custom)
            if signatures(out) != expected_slices:
                raise AssertionError((exe, flags, out))


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'qqc', 'std'):
        parser.add_argument(f'--{flag}', type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-effects-') as temp:
        check(args.qq, args.qqc, args.std, Path(temp))
    print('Exact documentation effect checks passed')
