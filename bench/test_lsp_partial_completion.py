#!/usr/bin/env python3
"""Check completion in unfinished calls and member expressions."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .lsp_harness import ROOT, span, units
    from .lsp_test_server import server
else:
    from lsp_harness import ROOT, span, units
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
    (root / 'sub').mkdir()
    (root / 'sub' / 'helper.qq').write_text(OTHER)
    main = root / 'main.qq'
    uri = main.as_uri()
    direct = {'count': 'Count the input.', 'count_unlisted': None, 'count_package': None}
    exported = {'count': 'Count the input.'}
    cases = (
        ('import leaf.*', 'coun', direct),
        ('import sub/helper as api', 'api.coun(', {'count': 'Count a different input.'}),
        ('import sub/helper as api', 'helper.coun(', {}),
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


def check_language_items(qq, root):
    uri = (root / 'keywords.qq').as_uri()
    cases = (('tr', 'trust'), ('ca', 'catch'), ('mm', 'mmio'), ('Own', 'OwnedFn'))
    source = 'main():\n' + ''.join(f' {prefix}\n' for prefix, _ in cases)
    with server(qq, root) as client:
        diags = client.edit('Open', source, 1, uri)
        if [d['code'] for d in diags] != ['E108'] * len(cases):
            raise AssertionError(diags)
        for line, (prefix, name) in enumerate(cases, 1):
            labels = client.labels(line, 1 + units(prefix), uri)
            if name not in labels:
                raise AssertionError((prefix, name, labels))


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


def check_dot(qq, root):
    uri = (root / 'dot.qq').as_uri()
    peer = root / 'records.qq'
    # The receiver type and its documentation are visible only in this unsaved overlay.
    records = ('struct Inner: value uint\nstruct Outer: inner Inner\n'
               '/// Adjust the value.\nInner.adjust(n uint) uint: value+n\n'
               'make() Inner: Inner{value=1}\n'
               'wrap<T>(item T, n uint=0) T { _=n; item }\n')
    peer.write_text('make() uint: 1\n')
    members = {'value': (5, None), 'adjust': (2, 'Adjust the value.')}
    cases = (
        ('main(r api.Inner) uint: r.', '', members),
        ('main(r api.Outer) uint: r.inner.', '\n', members),
        ('main() uint: api.wrap(item=api.make()).', '  // unfinished\n', members),
        ('main(r api.Outer) uint: (r.inner).', '\n', members),
        ('main(r api.Inner) { _="é🙂"; _=r.', ' }\r\n', members),
        ('main(r api.Inner) uint: r.v', '\n', {'value': (5, None)}),
        ('main() uint: api.', '\n', {'Inner': (7, None), 'Outer': (7, None),
                                    'make': (3, None), 'wrap': (3, None)}),
        ('main(r api.Inner) { _="é🙂."', '; _=r. }\n', {}),
    )
    with server(qq, root, rootUri=root.as_uri()) as client:
        if diags := client.edit('Open', records, 1, peer.as_uri()):
            raise AssertionError(diags)
        for version, (prefix, suffix, wanted) in enumerate(cases, 1):
            source = f'import records as api\r\n{prefix}{suffix}'
            diags = client.edit('Open' if version == 1 else 'Change', source, version, uri)
            if not any(diag['code'] == ('E109' if prefix.endswith('.v') else 'E011') for diag in diags):
                raise AssertionError(diags)
            for _ in range(2):
                items = client.at('completion', 1, units(prefix), uri)
                actual = {item['label']: (item['kind'], item.get('documentation')) for item in items}
                if actual != wanted or len(items) != len(wanted):
                    raise AssertionError((prefix, actual, wanted, diags))
                if client.published[uri]['version'] != version or client.published[uri]['diagnostics'] != diags:
                    raise AssertionError(client.published[uri])
        # A ranged edit after completion must still use the original UTF-16 offsets.
        prefix = 'main(r api.Inner) { _="é🙂"; _=r.'
        version = len(cases) + 1
        source = f'import records as api\n{prefix} }}\n'
        client.edit('Change', source, version, uri)
        items = client.at('completion', 1, units(prefix), uri)
        if {item['label'] for item in items} != set(members):
            raise AssertionError(items)
        client.send('textDocument/didChange', {
            'textDocument': {'uri': uri, 'version': version + 1},
            'contentChanges': [{'range': span(1, units(prefix), units(prefix)), 'text': 'value'}],
        })
        if diags := client.receive(uri, version + 1)['params']['diagnostics']:
            raise AssertionError(diags)

        # Exercise pool-owned virtual text too.
        virtual = 'untitled:dot.qq'
        stem = 'main(r Inner) uint: r.'
        client.edit('Open', records + stem, 1, virtual)
        for _ in range(3):
            items = client.at('completion', records.count('\n'), units(stem), virtual)
            if {item['label'] for item in items} != set(members):
                raise AssertionError(items)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-lsp-partial-') as directory:
        root = Path(directory).resolve()
        binary = args.qq.resolve()
        check_language_items(binary, root)
        check(binary, root)
        check_completion_kinds(binary, root)
        check_dot(binary, root)
    print('Completion retains parsed import precedence through unfinished calls')
    print('LSP language completion checks passed')
    print('Completion kinds match client capabilities')
    print('Completion after a dot preserves open buffers and diagnostics')


if __name__ == '__main__':
    main()
