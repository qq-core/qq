#!/usr/bin/env python3
"""Check receipt identity when a source tree moves or its path spelling changes."""

import argparse
from hashlib import sha256
import json
from pathlib import Path
import subprocess
import tempfile

from torture_output import compiler_env

ROOT = Path(__file__).resolve().parents[1]
MAIN = 'import std/str\nimport "./std/helper"\nmain() uses io: puts(str.trim(helper.message()))\n'
MANIFEST = 'name = "receipt-demo"\nversion = "0.1.0"\nentry = "src/main.qq"\n'
HELPER = 'message() str: "  receipt relocation  "\n'


def build(qq, project, source, out, target):
    receipt = out.with_suffix('.json')
    command = [str(qq), 'build', '--release', '-t', target, '--verify-output',
               '--receipt', str(receipt), '-o', str(out)]
    if source is not None:
        command.append(str(source))
    subprocess.run(command, cwd=project, env=compiler_env(), timeout=60, check=True)
    data = out.read_bytes()
    raw = receipt.read_bytes()
    metadata = json.loads(raw)
    if metadata['backend_verified'] is not True or metadata['target'] != target:
        raise AssertionError(metadata)
    if metadata['artifact_sha256'] != sha256(data).hexdigest():
        raise AssertionError(metadata)
    return data, raw, metadata['source_sha256']


def check(qq, root, target):
    roots = [root / 'ordinary' / 'app', root / 'std' / 'app']
    results = []
    for index, project in enumerate(roots):
        source = project / 'src' / 'main.qq'
        helper = source.parent / 'std' / 'helper.qq'
        helper.parent.mkdir(parents=True)
        (project / 'qq.toml').write_text(MANIFEST, encoding='utf-8')
        source.write_text(MAIN, encoding='utf-8')
        helper.write_text(HELPER, encoding='utf-8')
        variants = (
            ('absolute', project, source),
            ('relative', project, source.relative_to(project)),
            ('source-dir', source.parent, Path(source.name)),
            ('manifest', project, None),
        )
        for kind, directory, arg in variants:
            results.append(build(qq, directory, arg, root / f'{index}-{kind}.bin', target))
    artifact, receipt, source_hash = results[0]
    if not all(row[0] == artifact for row in results):
        raise AssertionError(f'{target} relocation changed machine output')
    if not all(row[1] == receipt for row in results):
        raise AssertionError((target, [row[2] for row in results]))
    changed = roots[0] / 'src' / 'std' / 'helper.qq'
    changed.write_text(HELPER + '// Different source bytes.\n', encoding='utf-8')
    new_artifact, _, new_hash = build(qq, roots[0], roots[0] / 'src' / 'main.qq', root / 'changed.bin', target)
    if new_artifact != artifact or new_hash == source_hash:
        raise AssertionError((target, new_hash, source_hash))
    print(f'PASS {target} identical receipts across eight invocations and a source-only change')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin' / 'qq')
    parser.add_argument('--target', action='append')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-receipt-relocation-') as folder:
        for target in args.target or ['x86_64-linux', 'wasm32-wasi']:
            check(args.qq.resolve(), Path(folder) / target, target)


if __name__ == '__main__':
    main()
