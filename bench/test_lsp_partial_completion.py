#!/usr/bin/env python3
"""Check import precedence when a call is still being typed."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .lsp_harness import ROOT, units
    from .lsp_test_server import server
else:
    from lsp_harness import ROOT, units
    from lsp_test_server import server


LEAF = '''/// Count the input.
count(input uint) uint: input+1
count_unlisted() uint: 3
pkg count_package() uint: 4
_count() uint: 5
'''
OTHER = '''/// Count a different input.
count(extra uint) uint: extra
'''


def check(qq, root):
    for name, text in {
        'leaf': LEAF,
        'other': OTHER,
        'fallback': 'count(wild uint) uint: wild\n',
        'left': 'pub import leaf: count\n',
        'right': 'pub import "./leaf.qq": count\n',
        'facade': 'pub import left: count\npub import right: count\n',
    }.items():
        (root / f'{name}.qq').write_text(text)
    main = root / 'main.qq'
    uri = main.as_uri()
    direct = {'count': 'Count the input.', 'count_unlisted': None, 'count_package': None}
    exported = {'count': 'Count the input.'}
    cases = (
        ('import leaf.*', 'coun', direct),
        ('import leaf.*', 'coun(', direct),
        ('import facade.*', 'coun(', exported),
        ('import facade: count', 'coun(', exported),
        ('import facade as api', 'api.coun(', exported),
        ('import left.*\nimport right.*', 'coun(', exported),
        ('import facade.*\nimport other.*', 'coun(', {}),
        ('import facade: count\nimport other: count', 'coun(', {}),
        ('import fallback.*\nimport facade: count\nimport other: count', 'coun(', {}),
        ('import other: count\nimport facade: count\nimport fallback.*', 'coun(', {}),
        ('import other.*\nimport facade: count', 'coun(', exported),
        ('import facade.*\nimport other: count', 'coun(', {'count': 'Count a different input.'}),
        ('import facade.*\n/// Count the local input.\ncount() uint: 0', 'coun(', {'count': 'Count the local input.'}),
        ('import leaf.*', '_coun(', {}),
    )
    with server(qq, root, rootUri=root.as_uri()) as client:
        for i, (imports, tail, wanted) in enumerate(cases, 1):
            row = f'main() uint: {tail}'
            src = f'{imports}\n{row}\n'
            main.write_text(src)
            ds = client.edit('Open' if i == 1 else 'Change', src, i, uri)
            code = 'E010' if tail.endswith('(') else 'E108'
            if not any(diag['code'] == code for diag in ds):
                raise AssertionError((imports, tail, ds))
            items = client.at('completion', len(imports.splitlines()), units(row.rstrip('(')), uri)
            actual = {item['label']: item.get('documentation') for item in items}
            if actual != wanted or len(items) != len(wanted):
                raise AssertionError((imports, tail, actual, wanted, items))


def check_completion_kinds(qq, root):
    uri = 'untitled:completion-kinds.qq'
    source = ('const ProbeLimit=7\nstruct ProbeRecord: size uint\n'
              'type ProbeError = skipped\nmain() uint: ProbeLimit\n')
    labels = ('ProbeLimit', 'ProbeRecord', 'ProbeError')
    for selected, kinds in ((None, (6, 7, 7)), ([], (6, 7, 7)), ([21], (21, 7, 7)),
                            ([22], (6, 22, 7)), ([25], (6, 7, 25)), ([21, 22, 25], (21, 22, 25))):
        completion = {} if selected is None else {'completionItemKind': {'valueSet': selected}}
        caps = {'textDocument': {'completion': completion}}
        with server(qq, root, capabilities=caps) as client:
            diags = client.edit('Open', source, 1, uri)
            if diags:
                raise AssertionError(diags)
            items = client.at('completion', 3, units('main() uint: Probe'), uri)
            actual = {item['label']: item['kind'] for item in items}
            wanted = dict(zip(labels, kinds))
            if actual != wanted or len(items) != len(wanted):
                raise AssertionError((selected, actual, wanted))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-lsp-partial-') as directory:
        root = Path(directory).resolve()
        binary = args.qq.resolve()
        check(binary, root)
        check_completion_kinds(binary, root)
    print('Completion retains parsed import precedence through unfinished calls')
    print('Completion kinds match client capabilities')


if __name__ == '__main__':
    main()
