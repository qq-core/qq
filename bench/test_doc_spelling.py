#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check concise spelling recovery for exact SDK cards and guide selections."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile


def check(qq, std, root):
    def miss(*args, sdk=std, hint=None, code=2, stdout=''):
        proc = subprocess.run(
            [qq, *args], cwd=root, env=dict(os.environ, QQ_STD=str(sdk)),
            capture_output=True, text=True, timeout=20,
        )
        if (proc.returncode, proc.stdout) != (code, stdout):
            raise AssertionError((args, proc))
        lines = [line for line in proc.stderr.splitlines() if 'Did you mean ' in line]
        if lines != ([] if hint is None else [hint]) and not (
            args[0] == 'guide' and hint is not None and len(lines) == 1 and hint in lines[0]
        ):
            raise AssertionError((args, proc.stderr))
        return proc.stderr

    miss('doc', 'std/fs.wrtie_atomic', hint='Did you mean std/fs.write_atomic?')
    miss('doc', 'std/http.listen', hint='Did you mean std/http.serve_listen?')
    miss('doc', 'std/str.Buf.push_hex_slice_u64', hint='Did you mean std/str.Buf.push_hex_slice?')
    miss('doc', 'std/str.Buf.push_hex_u46', hint='Did you mean std/str.Buf.push_hex_u64?')
    miss('doc', 'std/str.Buf.push_str', hint='Did you mean std/str.Buf.push?')
    miss('doc', 'std/str.Buf.push_hex_u128')
    miss('doc', 'std/str.Buf.push_hex_tail')
    miss('doc', 'std/sync.pool', hint='Did you mean std/sync.Pool, std/sync.pool_new?')
    miss('doc', '--compact', 'std/collections.heap',
         hint='Did you mean std/collections.Heap, std/collections.heap_new?')
    miss('doc', 'std/sync.Chan.sned', hint='Did you mean std/sync.Chan.send?')
    miss('doc', 'std/sync.Cahn.send', hint='Did you mean std/sync.Chan.send?')
    miss('doc', '--compact', 'std/regex.Match.strat', hint='Did you mean std/regex.Match.start?')
    hit = 'std/str.Buf.push_hex_u64'
    card = subprocess.run(
        [qq, 'doc', hit], cwd=root, env=dict(os.environ, QQ_STD=str(std)),
        capture_output=True, text=True, timeout=20, check=True,
    ).stdout
    miss('doc', hit, 'std/sync.Chan.sned', hint='Did you mean std/sync.Chan.send?', stdout=f'{hit}\n{card}')
    missing_root = 'std/jsno.parse'
    unavailable = miss('doc', missing_root, hint='Did you mean std/json?', code=1)
    assert miss('doc', hit, missing_root, hint='Did you mean std/json?', code=1) == unavailable
    assert 'qq doc --compact <mod>' in miss('guide', 'std', 'jsno', hint='Did you mean std/json?')
    miss('guide', 'std', 'std/uncode.qq', hint='Did you mean std/unicode?')
    for arg, module in [('glob', 'glob'), ('std/tls_net.qq', 'tls_net')]:
        note = miss('guide', 'std', arg)
        assert note == f"qq guide std: no selection for '{arg}'. Use qq doc --compact std/{module}.\n", note
    miss('doc', 'std/fs.' + 'q' * 100)

    sdk = root / 'std'
    sdk.mkdir()
    (sdk / 'spelling.qq').write_text('''read_file() uint: 1
read_fill() uint: 2
open_fast_file() uint: 7
seal_now() uint: 8
seals() uint: 9
pkg label_secret() uint: 3
_label_private() uint: 4
struct Device:
 level uint
 read_fill uint
 pkg serial uint
 _secret uint
Device.send(b str) uint: b.len
Device.pack(b str, n uint) uint: b.len+n
Device.save(b *str): _=b
Device.store<str>(v str) str: v
struct Tray<bytes>: slot bytes
Tray<bytes>.write(b bytes) bytes: b
Tray.take(b bytes) bytes: b
Tray<T>.insert(b bytes) bytes: b
Device.read_file() uint: 5
Device._hidden() uint: 6
device_new() uint: 7
struct Unit: value uint
pkg unit_new() Unit: Unit{}
struct Ring: size uint
Ring.ring_new() Ring: Ring{}
enum State: Ready, Busy
iface Reader:
 write(n uint) bool
 _reset() uint
pkg struct PackageOwner: token uint
struct _PrivateOwner: token uint
''', encoding='utf-8')
    miss('doc', 'std/spelling.Device.read_file_u8', sdk=sdk, hint='Did you mean std/spelling.Device.read_file?')
    miss('doc', '--compact', 'std/spelling.Device.send_str', sdk=sdk, hint='Did you mean std/spelling.Device.send?')
    for method in ('send_byte', 'pack_str', 'save_str'):
        miss('doc', f'std/spelling.Device.{method}', sdk=sdk)
    (sdk / 'shelf.qq').write_text('pub import "std/spelling": Tray, Device\n', encoding='utf-8')
    for mod in ('std/spelling', 'std/shelf'):
        for selector in ('Device.store_str', 'Tray<uint>.write_bytes', 'Tray<uint>.take_bytes'):
            miss('doc', f'{mod}.{selector}', sdk=sdk)
        miss('doc', f'{mod}.Tray<uint>.insert_bytes', sdk=sdk, hint=f'Did you mean {mod}.Tray.insert?')
    for name in ('Device', 'Unit', 'Ring'):
        miss('doc', 'std/spelling.' + name.lower(), sdk=sdk, hint=f'Did you mean std/spelling.{name}?')
    miss('doc', 'std/spelling.read_fily', sdk=sdk)
    miss('doc', 'std/spelling.read', sdk=sdk)
    miss('doc', 'std/spelling.ast', sdk=sdk)
    miss('doc', 'std/spelling.secret', sdk=sdk)
    for wrong, right in (('fast', 'open_fast_file'), ('fast_file', 'open_fast_file'),
                         ('Device.file', 'Device.read_file'), ('seal', 'seals')):
        miss('doc', '--compact', 'std/spelling.' + wrong, sdk=sdk,
             hint=f'Did you mean std/spelling.{right}?')
    miss('doc', 'std/spelling.label_secert', sdk=sdk)
    miss('doc', 'std/spelling.label_priavte', sdk=sdk)
    miss('doc', 'std/spelling.Device.hidden', sdk=sdk)
    for wrong, right in (
        ('Device.levle', 'Device.level'),
        ('Deviec.level', 'Device.level'),
        ('State.Raedy', 'State.Ready'),
        ('Reader.wirte', 'Reader.write'),
        ('Raeder.write', 'Reader.write'),
    ):
        miss('doc', 'std/spelling.' + wrong, sdk=sdk, hint=f'Did you mean std/spelling.{right}?')
    for wrong in ('Device.read_fily', 'Device.serail', 'Device._sceret', 'Reader._rset',
                  'PackageOnwer.token', '_PrivateOnwer.token', 'Wrong.level'):
        miss('doc', 'std/spelling.' + wrong, sdk=sdk)


def sdk_guide_roundtrip(qq, root):
    project = root / 'project'
    sdk = root / 'sdk'
    sdk.mkdir()
    alias = 'std/sdk_roundtrip'
    local = project / alias
    local.mkdir(parents=True)
    sdk_source = sdk / 'sdk_roundtrip.qq'
    sdk_source.write_text('sdk_choice() uint: 1\n', encoding='utf-8')
    (sdk / 'sdk_roundtrp.qq').mkdir()
    (sdk / '_sdk_roundtrp.qq').touch()

    def run(*args):
        return subprocess.run(
            [qq, *args], cwd=project, env=dict(os.environ, QQ_STD=str(sdk)),
            capture_output=True, text=True, timeout=20,
        )

    hint = run('guide', 'std', 'sdk_roundtrip')
    assert hint.returncode == 2 and not hint.stdout, hint
    prefix = "qq guide std: no selection for 'sdk_roundtrip'. Use qq "
    assert hint.stderr == f'{prefix}doc --compact {alias}.\n', hint
    typo = run('guide', 'std', 'sdk_roundtrp')
    assert typo.returncode == 2 and not typo.stdout, typo
    expected = (
        f"qq guide std: no selection for 'sdk_roundtrp'. Did you mean {alias}? "
        "Use qq doc --compact <mod> for an SDK module summary.\n"
    )
    assert typo.stderr == expected, typo
    card = hint.stderr.removeprefix(prefix).removesuffix('.\n').split()
    sdk_doc = run(*card)
    assert sdk_doc.returncode == 0 and not sdk_doc.stderr and 'sdk_choice() uint' in sdk_doc.stdout, sdk_doc
    for opts in ((alias,), ('--html', alias), (alias + '.sdk_choice',), ('--compact', alias + '.sdk_choice')):
        page = run('doc', *opts)
        assert page.returncode == 0 and not page.stderr and 'sdk_choice' in page.stdout, page

    checked = run('check', '--no-cache', '--json', alias)
    assert checked.returncode == 1 and not checked.stderr, checked
    assert [e['code'] for e in json.loads(checked.stdout)['errors']] == ['E001'], checked
    local.rmdir()
    checked = run('check', '--no-cache', '--json', alias)
    assert checked.returncode == 0 and not checked.stderr and json.loads(checked.stdout)['ok'], checked
    local.mkdir()
    local.with_suffix('.qq').mkdir()
    explicit_dir = run('doc', '--compact', alias + '.qq')
    assert explicit_dir.returncode == 1 and not explicit_dir.stdout and 'error[E001]' in explicit_dir.stderr, explicit_dir
    local.with_suffix('.qq').rmdir()

    tail = 'Use qq doc --compact <mod> for an SDK module summary.\n'
    path_like = 'std/../sdk_roundtrip'
    bad_selector = run('guide', 'std', path_like)
    assert bad_selector.returncode == 2 and not bad_selector.stdout and bad_selector.stderr.endswith(tail), bad_selector
    (project / 'sdk_roundtrip').mkdir()
    (sdk.parent / 'sdk_roundtrip.qq').write_text('outside_choice() uint: 3\n', encoding='utf-8')
    bad_doc = run('doc', '--compact', path_like)
    assert bad_doc.returncode == 1 and not bad_doc.stdout and 'error[E001]' in bad_doc.stderr, bad_doc

    sdk_source.rename(sdk / 'saved_source.qq')
    missing = run(*card)
    assert missing.returncode == 1 and not missing.stdout, missing
    assert f'error[E001]: qqc: module is not a regular file: {alias}' in missing.stderr, missing
    sdk_source.mkdir()
    directory = run(*card)
    assert (directory.returncode, directory.stdout, directory.stderr) == (1, '', missing.stderr), directory
    sdk_source.rmdir()
    (sdk / 'saved_source.qq').rename(sdk_source)

    local.rmdir()
    local.write_text('local_choice() uint: 2\n', encoding='utf-8')
    explicit = run(*card)
    assert explicit.returncode == 0 and not explicit.stderr and 'local_choice() uint' in explicit.stdout, explicit
    assert 'sdk_choice' not in explicit.stdout, explicit
    if os.name != 'nt':
        local.rename(local.with_suffix('.qq'))
        local.symlink_to(local.with_suffix('.qq').name)
        linked = run(*card)
        assert linked.returncode == 1 and not linked.stdout and 'symlinked module rejected' in linked.stderr, linked


def sdk_search_fallback(qq, std, root):
    def run(*args):
        return subprocess.run(
            [qq, *args], cwd=root, env=dict(os.environ, QQ_STD=str(std)),
            capture_output=True, text=True, timeout=20,
        )

    hint = run('guide', 'std', 'std/filesystem.qq')
    assert hint.returncode == 2 and not hint.stdout, hint
    assert hint.stderr.split('`')[1:-1] == ['qq find filesystem'], hint
    command = hint.stderr.split('`')[1].split()
    found = run(*command[1:])
    assert found.returncode == 0 and not found.stderr, found
    assert any(line.startswith('std/fs.qq:') for line in found.stdout.splitlines()), found

    for opts in (('--compact', 'std/buf'), ('--no-deps', 'std/buf.qq')):
        hint = run('doc', *opts)
        assert hint.returncode == 1 and not hint.stdout and 'error[E001]' in hint.stderr, hint
        assert hint.stderr.split('`')[1:-1] == ['qq find buf'], hint
    command = hint.stderr.split('`')[1].split()
    found = run(*command[1:])
    assert found.returncode == 0 and not found.stderr, found
    first = found.stdout.splitlines()[0]
    assert first.startswith('std/str.qq:') and ' struct Buf ' in first, found

    bad = run('guide', 'std', 'filesystem?')
    assert bad.returncode == 2 and not bad.stdout, bad
    assert bad.stderr == (
        "qq guide std: no selection for 'filesystem?'. Use qq doc --compact <mod> for an SDK module summary.\n"
    ), bad


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'std'):
        parser.add_argument(f'--{flag}', type=lambda s: Path(s).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-spelling-') as temp:
        check(args.qq, args.std, Path(temp))
        sdk_guide_roundtrip(args.qq, Path(temp))
        sdk_search_fallback(args.qq, args.std, Path(temp))
    print('SDK spelling recovery checks passed')
