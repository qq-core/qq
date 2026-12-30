#!/usr/bin/env python3
"""Check SDK catalogue and search when the configured path has a symlinked parent."""

import argparse
import json
import os
from pathlib import Path
import subprocess
import tempfile

from seed_fixture import seed_copy


def check_public_modules(run, root):
    sdk = root / 'public'
    sdk.mkdir(exist_ok=True)
    modules = {
        'constants': 'const SIZE=1',
        'foreign': 'extern "read_count" read_count() word uses io',
        'forward': 'pub import std/constants: SIZE',
        'state': 'mut number uint=3',
        'types': 'struct Box: value uint\nBox.get() uint: value',
        'helpers': ('pkg const SIZE=1\nconst _PRIVATE=2\npkg struct Hidden: value uint\n'
                    'Hidden.get() uint: value\nstruct _Box: value uint\n_Box.get() uint: value'),
        'tests': 'test "local": assert(true)',
        'imports': 'import std/constants: SIZE',
        '_private': 'const SIZE=2',
    }
    for name, source in modules.items():
        (sdk / f'{name}.qq').write_text(source + '\n', encoding='utf-8')
    counts = [('constants', 0, 0), ('foreign', 0, 0), ('forward', 0, 0),
              ('state', 0, 0), ('types', 1, 1)]
    plain = run(sdk, 'std')
    data = run(sdk, 'std', '--json')
    if plain.returncode or plain.stderr or plain.stdout.splitlines() != [name for name, _, _ in counts]:
        raise AssertionError(plain)
    if data.returncode or data.stderr or [
        (row['name'], row['types'], row['fns']) for row in json.loads(data.stdout)
    ] != counts:
        raise AssertionError(data)


def check(compiler, root):
    def run(directory, *args):
        return subprocess.run(
            [compiler, *args], cwd=root, env=dict(os.environ, QQ_STD=str(directory), QQ_NO_CACHE='1'),
            capture_output=True, text=True, timeout=30,
        )

    check_public_modules(run, root)
    if os.name == 'nt':
        return
    setup = (
        (('std', '--json'), lambda data: [row['name'] for row in data] == ['catalog_sample']),
        (('find', '--json', 'catalog_needle'), lambda data: [row['name'] for row in data] == ['catalog_needle']),
        (('check', '--json', 'std/catalog_sample'), lambda data: data['ok']),
    )
    for args, verify in setup:
        clean = run('install/sdk', *args)
        assert clean.returncode == 0 and not clean.stderr and verify(json.loads(clean.stdout)), clean
        for sdk in ('linked/sdk', root / 'linked' / 'sdk', 'direct'):
            linked = run(sdk, *args)
            assert (linked.returncode, linked.stdout, linked.stderr) == (0, clean.stdout, ''), linked


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'qqc'):
        parser.add_argument(f'--{flag}', type=lambda arg: Path(arg).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-sdk-catalog-') as temp:
        root = Path(temp).resolve()
        sdk = root / 'install' / 'sdk'
        sdk.mkdir(parents=True)
        (sdk / 'catalog_sample.qq').write_text('catalog_needle() uint: 6\n', encoding='utf-8')
        if os.name != 'nt':
            (sdk / 'linked_sample.qq').symlink_to('catalog_sample.qq')
            (root / 'linked').symlink_to('install', target_is_directory=True)
            (root / 'direct').symlink_to('install/sdk', target_is_directory=True)
        seed = seed_copy(root, args.qqc, forward_to=args.qq)
        for compiler in (args.qq, seed):
            check(compiler, root)
            print(f'{compiler.name} SDK catalogue paths passed')


if __name__ == '__main__':
    main()
