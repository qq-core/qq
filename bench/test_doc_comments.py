#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check that documentation ranges skip multiline literal bodies."""

import argparse
from pathlib import Path
from tempfile import TemporaryDirectory

from lsp_harness import ROOT, change, replace, require
from seed_fixture import seed_copy
from test_introspection import run
from lsp_test_server import server


TOP = '''hold() str: r"Before
/// literal_note"
next(n uint) uint: n
/// This is a genuine note.
kept() uint: 5
tail() str: r"Before
/// literal_tail"
/// This note follows the string.
after() uint: 3
'''
HASHED = '''hold() str: r##"Before
/// literal_note"##
next(n uint) uint: n
/// This is a genuine note.
kept() uint: 5
'''
FIELDS = '''struct Buffer {
 /// Keep the note inside braces.
 first uint
 data uint[r"Before
/// field_literal".len]
 next uint
}
'''
IMPORT = '''import r"missing
/// import_literal"
first() uint: 2
'''
FORMATTED = '''hold() str.Buf uses alloc: f"{r"Before
/// interpolation_literal"}"
next() uint: 2
'''
RECOVERED = '''previous() uint: 4
@unrecognized r"Before
/// recovery_literal"
next() uint: 5
'''


def check_docs(qq, root, std, as_seed):
    sdk = root / 'std'
    for name, source in (('top', TOP), ('hashed', HASHED), ('fields', FIELDS), ('imports', IMPORT), ('formatted', FORMATTED)):
        (sdk / (name + '.qq')).write_bytes(source.replace('\n', '\r\n').encode())

    def result(sdk_dir, *cmd):
        completed = run(qq, sdk_dir, *cmd)
        require(completed.returncode == 0 and not completed.stderr, (as_seed, cmd, completed))
        return completed.stdout

    for flags in ((), ('--html',)):
        text = result(sdk, 'doc', *flags, '--no-deps', str(sdk / 'top.qq'))
        require('literal_note' not in text and 'This is a genuine note.' in text, text)
        require('literal_tail' not in text and 'This note follows the string.' in text, text)
        hashed = result(sdk, 'doc', *flags, '--no-deps', str(sdk / 'hashed.qq'))
        require('literal_note' not in hashed and 'This is a genuine note.' in hashed, hashed)
    cards = result(sdk, 'doc', '--compact', 'std/top.next', 'std/top.after')
    require('literal_note' not in cards and 'literal_tail' not in cards, cards)
    require('This note follows the string.' in cards, cards)
    require('interpolation_literal' not in result(std, 'doc', '--no-deps', str(sdk / 'formatted.qq')), 'multiline interpolation reported as a note')
    require('field_literal' not in result(sdk, 'doc', 'std/fields.Buffer.next'), 'field note crosses a string')
    require('Keep the note inside braces.' in result(sdk, 'doc', 'std/fields.Buffer.first'), 'missing note on the first field')
    hit = result(sdk, 'find', 'import_literal', '--json')
    require('imports' not in hit, hit)
    require('import_literal' not in result(sdk, 'std', '--json', 'std/imports'), 'import note crosses a string')


def check_editor(qq, root):
    capability = {'capabilities': {'textDocument': {'documentSymbol': {'hierarchicalDocumentSymbolSupport': True}}}}
    uri = (root / 'edited name-é.qq').as_uri()
    call = 'read() uint: next(1)'
    start = call.index('next')
    marker = '/// literal_note'
    raw, plain = 'r"Before', '"Before"'
    text = TOP.replace('/// literal_note"\nnext(n uint) uint: n\n',
                       f'{marker}"\nnext(n uint) uint: n\n{call}\n')

    def outline(c, path):
        rows = c.call('textDocument/documentSymbol', {'textDocument': {'uri': path}})
        selected, = (row for row in rows if row['name'] == 'next')
        return selected

    def check_revision(c, genuine):
        item = outline(c, uri)
        require(item['selectionRange']['start']['line'] == 2, item)
        require(item['range']['start']['line'] == (1 if genuine else 2), item)
        tip = c.hover(3, start, uri)
        require(tip and ('literal_note' in tip) == genuine, tip)
        items = c.at('completion', 3, start + 2, uri)
        selection, = (item for item in items if item['label'] == 'next')
        signature, = c.at('signatureHelp', 3, start + len('next('), uri)['signatures']
        for result in (selection, signature):
            require(result.get('documentation') == ('literal_note' if genuine else None), result)

    with server(qq, root, **capability) as c:
        require(not c.edit('Open', text, 1, uri), 'diagnostics in the initial editor buffer')
        check_revision(c, False)
        offset = len('hold() str: ')
        for v, literal, tail in ((2, plain, ' '), (3, raw, '"')):
            require(not change(c, uri, v, replace(0, offset, offset + len(raw), literal),
                              replace(1, len(marker), len(marker) + 1, tail)), 'diagnostics after changing delimiters')
            check_revision(c, v == 2)
        hashed = (root / 'hashed.qq').as_uri()
        require(not c.edit('Open', HASHED + call + '\n', 1, hashed), 'diagnostics in the hash-delimited raw string')
        item = outline(c, hashed)
        require(item['range']['start']['line'] == 2, item)
        tip = c.hover(5, start, hashed)
        require(tip and 'literal_note' not in tip, tip)
        recovered = (root / 'recover.qq').as_uri()
        require(c.edit('Open', RECOVERED, 1, recovered), 'expected recovery diagnostics')
        item = outline(c, recovered)
        require(item['range']['start']['line'] == item['selectionRange']['start']['line'] == 3, item)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    parser.add_argument('--qqc', type=Path, default=ROOT / 'target/release/qqc')
    parser.add_argument('--std', type=Path, default=ROOT / 'std')
    args = parser.parse_args()
    qq, qqc, std = args.qq.resolve(), args.qqc.resolve(), args.std.resolve()
    with TemporaryDirectory() as storage:
        root = Path(storage)
        (root / 'std').mkdir()
        seed = seed_copy(root, qqc, forward_to=qq)
        for compiler in (qq, seed):
            check_docs(compiler, root, std, compiler == seed)
            check_editor(compiler, root)
    print('Documentation comment range checks passed')


if __name__ == '__main__':
    main()
