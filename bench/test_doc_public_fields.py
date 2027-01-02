#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact documentation and guide visibility for declared record fields."""

import argparse
from html import unescape
import os
from pathlib import Path
import subprocess
import tempfile


def check(qq, std, root):
    def run(*args, sdk=std, status=0, partial=False):
        result = subprocess.run(
            [qq, *args], cwd=root, env=dict(os.environ, QQ_STD=str(sdk)),
            capture_output=True, text=True, timeout=20,
        )
        if result.returncode != status or (not partial and (result.stderr if status == 0 else result.stdout)):
            raise AssertionError((args, result))
        return result

    fd = 'std/net.TcpStream.fd'
    close = 'std/net.TcpStream.close'
    cards = {name: run('doc', name).stdout for name in (fd, close)}
    assert cards[fd].startswith('Signature: TcpStream.fd int\n'), cards[fd]
    for first, second in [(fd, close), (close, fd)]:
        batch = run('doc', first, second).stdout
        assert batch == f'{first}\n{cards[first]}{second}\n{cards[second]}', batch

    sdk = root / 'std'
    sdk.mkdir()
    (sdk / '_limits.qq').write_text('pkg const COUNT uint=5\n', encoding='utf-8')
    (sdk / 'bounds.qq').write_text('''import std/_limits as size
const _CAP half=2+1
const _HALF f64=-0.5
const KEEP uint=9
struct Frame<T>:
 data T[_CAP]
 bytes byte[size.COUNT]
 mixed byte[_CAP+KEEP]
take(x uint=_CAP, y uint=size.COUNT, z uint=KEEP) uint req x<=_CAP+size.COUNT: x+y+z
shadow<T>(data T, _CAP uint, f f64=-_HALF) uint req 0<=_CAP<=size.COUNT: _CAP
read(data const []byte) uint req data.len>_CAP&&data[_CAP]!=0: data.len
''', encoding='utf-8')
    fields = 'data T[3], bytes byte[5], mixed byte[3 + KEEP]'
    batch = run('doc', 'std/bounds.Frame', 'std/bounds.take', 'std/bounds.shadow',
                'std/bounds.read', sdk=sdk).stdout
    signatures = [
        'struct Frame<T> {' + fields + '}',
        'take(x uint = 3, y uint = 5, z uint = KEEP) uint req x <= (3 + 5)',
        'shadow<T>(data T, _CAP uint, f f64 = -(-0.5)) uint req 0 <= _CAP <= 5',
        'read(data const []byte) uint req (data.len > 3) && (data[3] != 0)',
    ]
    if [line for line in batch.splitlines() if line.startswith('Signature: ')] != [
            'Signature: ' + signature for signature in signatures]:
        raise AssertionError(batch)
    for flags in [(), ('--compact', '--all'), ('--html',)]:
        page = run('doc', *flags, 'std/bounds', sdk=sdk).stdout
        if fields not in page or 'take(x = 3, y = 5, z = KEEP) uint' not in page:
            raise AssertionError(page)

    (sdk / 'fields.qq').write_text('''struct Frame<T>:
 /// The payload.
 payload T
 /// The lower bound.
 low, high uint
 pkg package_only uint
 _scratch uint
struct _PrivateOwner: value uint
struct Range:
 _prefix _PrivateOwner
 low uint
 pkg internal _PrivateOwner
 high uint
struct Hidden: _entry _PrivateOwner
pkg struct PackageOwner: value uint
struct Outer: inner Frame<uint>
struct Device: state int
Device.stare() uint: 9
state() uint: 7
''', encoding='utf-8')

    for flags in [(), ('--html',)]:
        page = unescape(run('doc', *flags, 'std/fields', sdk=sdk).stdout)
        for signature in ('struct Frame<T> {payload T, low, high uint}',
                          'struct Range(32/8) {low@8 uint, high@24 uint}', 'struct Hidden(8/8) {}'):
            if signature not in page:
                raise AssertionError((flags, signature, page))

    for symbol, signature, note in [
        ('Frame.payload', 'Frame<T>.payload T', 'Documentation: The payload.'),
        ('Frame<uint>.payload', 'Frame<T>.payload T', 'Documentation: The payload.'),
        ('Frame.low', 'Frame<T>.low uint', 'Documentation: The lower bound.'),
        ('Frame.high', 'Frame<T>.high uint', ''),
        ('Outer.inner', 'Outer.inner Frame<uint>', ''),
        ('Device.state', 'Device.state int', ''),
        ('Device.stare', 'Device.stare() uint', ''),
        ('state', 'state() uint', ''),
    ]:
        card = run('doc', 'std/fields.' + symbol, sdk=sdk).stdout
        assert card.startswith('Signature: ' + signature + '\n'), card
        assert note in card if note else 'Documentation:' not in card, card

    device = 'std/fields.Device.state'
    device_card = run('doc', device, sdk=sdk).stdout
    for symbol in ('Frame.package_only', 'Frame._scratch', '_PrivateOwner.value',
                   'PackageOwner.value', 'Outer.payload', 'Outer.inner.payload'):
        name = 'std/fields.' + symbol
        miss = run('doc', device, name, sdk=sdk, status=2, partial=True)
        assert miss.stdout == f'{device}\n{device_card}', miss
        assert miss.stderr == f'qq doc: public symbol not found: {name}\n', miss

    net = sdk / 'net.qq'
    net.write_text('''struct TcpStream: pkg fd int
struct TcpListener: handle uint
struct Poller: count uint
struct PollWaker: count uint
listen() uint: 0
connect() uint: 0
TcpListener.port() uint: 0
TcpListener.accept() uint: 0
TcpStream.read_into() uint: 0
TcpStream.write_str_timeout() uint: 0
poller() uint: 0
Poller.add() uint: 0
Poller.wait() uint: 0
Poller.interrupted() bool: false
Poller.revents() uint: 0
Poller.clear() uint: 0
poller_with_waker() uint: 0
PollWaker.clone() PollWaker: PollWaker{}
PollWaker.wake() bool: false
Poller.woken() bool: false
''', encoding='utf-8')
    hidden = run('guide', 'std', 'net', sdk=sdk, status=1)
    assert hidden.stderr == 'qq guide std: expected one public net.TcpStream.fd in this SDK\n', hidden
    net.write_text(net.read_text(encoding='utf-8').replace('pkg fd', 'fd'), encoding='utf-8')
    direct = run('guide', 'std', 'net', sdk=sdk).stdout
    if 'TcpStream.fd int' not in direct:
        raise AssertionError(direct)

    origin = sdk / '_transport.qq'
    net.rename(origin)
    net.write_text('pub import std/_transport: listen,connect,TcpStream,TcpListener,poller,Poller,'
                   'poller_with_waker,PollWaker\n', encoding='utf-8')
    public = run('guide', 'std', 'net', sdk=sdk)
    if (public.returncode, public.stdout, public.stderr) != (0, direct, ''):
        raise AssertionError(public)
    origin.write_text(origin.read_text(encoding='utf-8').replace('fd int', 'pkg fd int'), encoding='utf-8')
    private = run('guide', 'std', 'net', sdk=sdk, status=1)
    if (private.returncode, private.stdout, private.stderr) != (1, '', hidden.stderr):
        raise AssertionError(private)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-public-fields-') as temp:
        check(args.qq, args.std, Path(temp))
    print('Public field documentation and guide checks passed')
