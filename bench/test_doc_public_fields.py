#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check exact documentation and guide visibility for declared record fields."""

import argparse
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
        assert result.returncode == status, (args, result)
        if not partial:
            assert not (result.stderr if status == 0 else result.stdout), (args, result)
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
    (sdk / 'fields.qq').write_text('''struct Frame<T>:
 /// The payload.
 payload T
 /// The lower bound.
 low, high uint
 pkg package_only uint
 _scratch uint
struct _PrivateOwner: value uint
pkg struct PackageOwner: value uint
struct Outer: inner Frame<uint>
struct Device: state int
Device.stare() uint: 9
state() uint: 7
''', encoding='utf-8')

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
