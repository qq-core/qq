#!/usr/bin/env python3
"""Check receipt identity when a source tree moves or its path spelling changes."""

import argparse
import json
from pathlib import Path
import subprocess
import tempfile

from direct_host import unique_fields
from torture_output import compiler_env
from verify_receipts import check_receipt_schema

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
    raw = receipt.read_bytes()
    metadata = json.loads(raw, object_pairs_hook=unique_fields)
    artifact = out / 'app.wasm' if target == 'web' else out
    check_receipt_schema(metadata, artifact, target, True)
    if not metadata['release']:
        raise ValueError(f'{target} expected a release receipt for {out.name}')
    return artifact.read_bytes(), raw, metadata['source_sha256']


def check(qq, root, target):
    roots = [root / 'ordinary' / 'app', root / 'std' / 'app']
    reference = None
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
            out = root / f'{index}-{kind}.bin'
            artifact, receipt, digest = build(qq, directory, arg, out, target)
            if reference is None:
                reference = artifact, receipt, digest
            elif artifact != reference[0]:
                raise ValueError(f'{target} relocation changed machine output for {out.name}')
            elif receipt != reference[1]:
                raise ValueError(f'{target} relocation changed the receipt for {out.name}')
    artifact, _, source_hash = reference
    changed = roots[0] / 'src' / 'std' / 'helper.qq'
    changed.write_text(HELPER + '// Different source bytes.\n', encoding='utf-8')
    new_artifact, _, new_hash = build(qq, roots[0], roots[0] / 'src' / 'main.qq', root / 'changed.bin', target)
    if new_artifact != artifact:
        raise ValueError(f'{target} comment edit changed machine output')
    if new_hash == source_hash:
        raise ValueError(f'{target} comment edit left the source digest unchanged')
    print(f'PASS {target} eight identical receipts and a new source digest after a comment edit')


def check_mode(qq, root):
    source = root / 'lookup.qq'
    source.write_text('import std/os\nmain() uint uses io:\n a byte[4]\n a[os.argv(0).len] as uint\n', encoding='utf-8')
    out, receipt = root / 'app', root / 'proof.json'
    command = [qq, 'build', '-t', 'x86_64-linux', '--release', '--verify-output', '-o', out, source]
    # Reject both orders before replacing either output, even with machine checks enabled.
    for path in (out, receipt):
        path.write_bytes(b'original')
    for flags in (['--unchecked', '--receipt', '-'], [f'--receipt={receipt}', '--unchecked']):
        result = subprocess.run([*command, *flags], cwd=root, env=compiler_env(), capture_output=True, timeout=60)
        if result.returncode != 2 or result.stdout or not all(x in result.stderr for x in (b'--unchecked', b'--receipt')):
            raise ValueError(f'unexpected unchecked receipt result {result}')
        if any(path.read_bytes() != b'original' for path in (out, receipt)):
            raise ValueError('rejected receipt changed an existing output')
    subprocess.run([*command, '--unchecked'], cwd=root, env=compiler_env(), check=True, timeout=60)
    if out.read_bytes() == b'original' or receipt.read_bytes() != b'original':
        raise ValueError('machine verification without a receipt changed the wrong output')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin' / 'qq')
    parser.add_argument('--target', action='append')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-receipt-relocation-') as folder:
        check_mode(args.qq.resolve(), Path(folder))
        for target in args.target or ['x86_64-linux', 'wasm32-wasi']:
            check(args.qq.resolve(), Path(folder) / target, target)


if __name__ == '__main__':
    main()
