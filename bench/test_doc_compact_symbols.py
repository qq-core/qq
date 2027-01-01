#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check compact documentation routing for SDK symbols and literal sources."""

import argparse
import json
from pathlib import Path
import shlex
import tempfile

from seed_fixture import seed_copy
from test_introspection import CONST_HELP, RECEIVER_NOTES, card_signatures, overflow_rows, run


def check_lookup_hint(compiler, sdk):
    def doc(*args):
        result = run(compiler, sdk, 'doc', *args)
        if result.returncode or result.stderr:
            raise AssertionError(result)
        return result.stdout

    internal = ('std/str_int', 'std/fs_ops')
    guidance = 'No public symbols. Search the SDK with qq find <symbol>.'
    expected = '\n'.join(f'{name}\n{guidance}\n' for name in internal)
    for flags in ((), ('--all',)):
        cards = doc('--compact', *flags, *internal)
        if cards != expected:
            raise AssertionError(cards)

    # Read names from the overflow rows and request their signatures in one call.
    cases = (
        ("std/fs", "write_atomic", "write_atomic(path, data str, durable bool = false)", "alloc io", "io, open, write"),
        ("std/bufio", "Reader.read_line_view", "Reader.read_line_view(scratch *str.Buf,", "alloc io", "read, toolong"),
        ("std/net", "TcpListener.accept", "TcpListener.accept() TcpStream", "net", "net"),
        ("std/time", "parse_rfc3339", "parse_rfc3339(s str) DateTime!badtime", "", "badtime"),
    )
    selectors = []
    batched = False
    for module, name, _, _, _ in cases:
        card = doc("--compact", module)
        before, names, _, examples = overflow_rows(module, card.splitlines()[1:])
        if name not in names or any(row.startswith(f"  {name}(") for row in before):
            raise AssertionError(card)
        lookup = doc(*examples)
        batched |= len(examples) == 2
        if lookup.count("Signature: ") != len(examples):
            raise AssertionError((card, lookup))
        selectors.append(f"{module}.{name}")
    if not batched:
        raise AssertionError("Missing batched lookup example")
    exact = doc(*selectors)
    sections = exact.rstrip("\n").split("\n\n")
    for selector, (_, _, signature, effects, errors), section in zip(selectors, cases, sections, strict=True):
        if not section.startswith(f"{selector}\nSignature: {signature}"):
            raise AssertionError(section)
        if (effects and f"Effects: {effects}" not in section
                or f"Error triggers: {errors}" not in section):
            raise AssertionError(section)

    full = doc("--compact", "--all", "std/fs")
    if (not any(line.startswith(f"  {cases[0][2]}") for line in full.splitlines())
            or "More names." in full or "qq doc --all" in full):
        raise AssertionError(full)

    toml = doc('--compact', 'std/toml').splitlines()
    methods = ('Doc.section(i) str', 'Doc.val(i) str', 'Doc.as_int(i) ?int', 'Doc.as_bool(i) ?bool',
               'Doc.get(sec, k str) ?str', 'Doc.find(sec, k str) ?uint', 'Doc.close() uses alloc')
    if (any(toml.count(f'  {sig}') != 1 for sig in methods)
            or not any(row.startswith('  parse(') for row in toml)
            or any(row.startswith('  Doc: ') for row in toml)):
        raise AssertionError(toml)


def check_receiver_notes(compiler, sdk):
    modules = ("std/sync", "std/regex", "std/par", "std/vec")
    readonly, mutating, generic = RECEIVER_NOTES
    expected = (
        "  Semaphore.acquire() uses sync" + mutating,
        "  Regex.close() uses alloc" + mutating,
        "  Regex.find_from(s str, pos) ?Match uses alloc" + readonly,
        "  SharedLock<T>.mutate(f Fn(*T) uses alloc io net sync) uses sync ..f" + generic,
    )
    full = run(compiler, sdk, "doc", "--compact", "--all", *modules)
    for args in (("--all", *modules), (*modules, "--all", "--compact")):
        alias = run(compiler, sdk, "doc", *args)
        if alias.returncode or alias.stderr or alias.stdout != full.stdout:
            raise AssertionError(alias)
    for module, card in zip(modules, full.stdout.rstrip().split("\n\n"), strict=True):
        if card_signatures(card)[0] != module:
            raise AssertionError(card)
    missing = set(expected).difference(full.stdout.splitlines())
    if full.returncode or full.stderr or missing:
        raise AssertionError((sorted(missing), full.returncode, full.stderr))
    overview = run(compiler, sdk, "doc", "--compact", *modules)
    if overview.returncode or overview.stderr or any(note in overview.stdout for note in (*RECEIVER_NOTES, CONST_HELP)):
        raise AssertionError(overview)


def check_thread_hint(card, query=''):
    prefix, suffix = 'Replace the type parameters in `', '` to check Send and Sync.'
    hints = [line for line in card.splitlines() if line.startswith(prefix)]
    if not query and not hints:
        return
    if (not query or len(hints) != 1 or not hints[0].endswith(suffix)
            or shlex.split(hints[0][len(prefix):-len(suffix)]) != ['qq', 'doc', query]):
        raise AssertionError((query, card))


def check_generic_thread_safety(compiler, sdk, local):
    base = 'std/owned_map.OwnedStrMap'
    capabilities = {'uint': 'Send, Sync', 'cell.NoSync': 'Send', 'str': '',
                    'Vec<uint>': 'Send, Sync', 'fs.File': 'Send, Sync', 'uint[2+1]': 'Send, Sync'}
    unresolved = ('vec.Vec<Missing>', 'uint,uint', '_Group', 'owned_map._Group',
                  'uint[_INLINE_MAX]', 'uint[map_hash.MAX_CAP % 3]',
                  'Fn(Missing) uint', 'Fn(uint) Missing', 'OwnedFn(Missing) uint')
    selectors = (base, *(f'{base}<{arg}>' for arg in (*capabilities, *unresolved)))
    for flags in ((), ('--compact',)):
        result = run(compiler, sdk, 'doc', *flags, *selectors)
        if result.returncode or result.stderr:
            raise AssertionError(result)
        cards = result.stdout.strip().split('\n\n')
        if len(cards) != len(selectors):
            raise AssertionError(result)
        check_thread_hint(cards[0], f'{base}<V>')
        if 'Thread safety:' in cards[0]:
            raise AssertionError(cards[0])
        for arg, card in zip((*capabilities, *unresolved), cards[1:]):
            check_thread_hint(card)
            label = capabilities.get(arg)
            wanted = [f'Thread safety: {label} for OwnedStrMap<{arg}>'] if label else []
            actual = [line for line in card.splitlines() if line.startswith('Thread safety:')]
            if actual != wanted:
                raise AssertionError((arg, wanted, card))
            if ('Could not resolve the type arguments' in card) != (arg in unresolved):
                raise AssertionError((arg, card))

        locked = 'std/par.Locked'
        result = run(compiler, sdk, 'doc', *flags, locked, f'{locked}<uint>', f'{locked}<str>')
        if result.returncode or result.stderr:
            raise AssertionError(result)
        bare, send, borrowed = result.stdout.strip().split('\n\n')
        check_thread_hint(bare, f'{locked}<T>')
        labels = [[line for line in card.splitlines() if line.startswith('Thread safety:')]
                  for card in (bare, send, borrowed)]
        if labels != [[], ['Thread safety: Send for Locked<uint>'], []]:
            raise AssertionError(result)

    quoted = "std/north/it's.Packet"
    nested = local / 'north'
    nested.mkdir(exist_ok=True)
    (nested / "it's.qq").write_text('enum Packet<T,U>: Empty, Item(T,U)\n')
    for flags in ((), ('--compact',)):
        result = run(compiler, local, 'doc', *flags, quoted, f'{quoted}<uint,bool>')
        if result.returncode or result.stderr:
            raise AssertionError(result)
        bare, concrete = result.stdout.strip().split('\n\n')
        check_thread_hint(bare, f'{quoted}<T, U>')
        check_thread_hint(concrete)
        if 'Thread safety:' in bare or 'Thread safety: Send, Sync for Packet<uint,bool>' not in concrete:
            raise AssertionError(result)

    file_type = f'{base}<fs.File>'
    alone = run(compiler, sdk, 'doc', '--compact', file_type)
    batch = run(compiler, sdk, 'doc', '--compact', 'std/fs.File', file_type)
    if (alone.returncode or alone.stderr or batch.returncode or batch.stderr
            or batch.stdout.rsplit(f'{file_type}\n', 1)[-1] != alone.stdout
            or 'Thread safety: Send, Sync for OwnedStrMap<fs.File>' not in alone.stdout):
        raise AssertionError((alone, batch))

    # Ask the checker which of the same payloads may move or be read across threads.
    source = local / 'thread_safety_probe.qq'
    for arg in ('uint', 'cell.NoSync', 'str', 'fs.File'):
        for ctor, required in (('shared_lock', 'Send'), ('shared', 'Sync')):
            source.write_text('import std/owned_map\nimport std/par\nimport std/cell\nimport std/fs\n'
                              'main() int uses io alloc sync:\n'
                              f' use handle=par.{ctor}(owned_map.new<{arg}>())\n 0\n')
            result = run(compiler, sdk, 'check', '--json', str(source))
            supported = required in capabilities[arg].split(', ')
            codes = [error['code'] for error in json.loads(result.stdout).get('errors', [])]
            if result.stderr or (result.returncode, codes) != ((0, []) if supported else (1, ['E134'])):
                raise AssertionError((arg, ctor, result))


def check_generic_module_identity(compiler, sdk):
    north, south = sdk / 'north', sdk / 'south'
    for directory in (north, south):
        directory.mkdir(exist_ok=True)
    (north / 'dup.qq').write_text('struct Wrap<T>: value T, label str\nstruct Part: label str\n')
    (south / 'dup.qq').write_text('struct Wrap<T>: value T\nenum Packet<T>: Empty, Item(T)\n')
    (sdk / 'dup.qq').write_text('struct Part: value uint\n')
    (north / 'ghost.qq').write_text('struct NestedOnly: value uint\n')
    (sdk / 'forward.qq').write_text('pub import std/north/dup: Wrap\n')

    cases = {
        'std/north/dup.Wrap<uint>': ('', False),
        'std/south/dup.Wrap<uint>': ('Send, Sync for Wrap<uint>', False),
        'std/south/dup.Wrap<dup.Part>': ('Send, Sync for Wrap<dup.Part>', False),
        'std/south/dup.Packet<uint>': ('Send, Sync for Packet<uint>', False),
        'std/south/dup.Wrap<ghost.NestedOnly>': ('', True),
        'std/north/ghost.NestedOnly': ('Send, Sync', False),
        'std/forward.Wrap<uint>': ('', False),
    }
    selectors = tuple(cases)
    for flags in ((), ('--compact',)):
        cards = {}
        for query, (badge, unresolved) in cases.items():
            result = run(compiler, sdk, 'doc', *flags, query)
            labels = [line for line in result.stdout.splitlines() if line.startswith('Thread safety:')]
            expected = [f'Thread safety: {badge}'] if badge else []
            if ((result.returncode, result.stderr, labels) != (0, '', expected)
                    or ('Could not resolve the type arguments' in result.stdout) != unresolved):
                raise AssertionError((query, result))
            cards[query] = result.stdout
        for order in (selectors, selectors[::-1]):
            result = run(compiler, sdk, 'doc', *flags, *order)
            expected = ''.join(f'{query}\n{cards[query]}' for query in order)
            if (result.returncode, result.stderr, result.stdout) != (0, '', expected):
                raise AssertionError((order, result))


def check_option_delimiter(compiler, sdk, cwd):
    cwd.mkdir()

    def call(*args):
        result = run(compiler, sdk, 'doc', *args, cwd=cwd)
        return result.returncode, result.stdout, result.stderr

    names = ('-entry.qq', '--compact', '--help', '--all', '--json')
    for i, name in enumerate(names):
        (cwd / name).write_text(f'probe{i}() uint: {i}\n', encoding='utf-8')
    query = 'std/fs.write_atomic'
    for flags, paths, marker in (
        ((), names, 'probe4()'),
        (('--html',), names[:1], '<!doctype html>'),
        (('--compact',), names[2:], 'probe3()'),
        (('--all',), names[1:], 'probe1()'),
        ((), (query,), 'Signature: write_atomic('),
        (('--compact',), (query, names[0]), 'Signature: write_atomic('),
    ):
        plain = call(*flags, *(('./' + p) if p.startswith('-') else p for p in paths))
        literal = call(*flags, '--', *paths)
        if plain[0] or plain[2] or marker not in plain[1] or literal != plain:
            raise AssertionError((flags, paths, plain, literal))

    report = call('--html', '-o', '--', '--', names[0])
    if report != (0, '', '') or (cwd / '--').read_text(encoding='utf-8') != call('--html', './-entry.qq')[1]:
        raise AssertionError(report)
    for args, bad in (
        (('--json', '--all', '--', '--json'), '--json'),
        (('std/fs', '--all', '--json'), '--json'),
        (('--compact', '--compact', '--', names[0]), '--compact'),
        (('--all', '--html', '--compact', '--', names[0]), '--html'),
    ):
        result = call(*args)
        if result != (2, '', f'qq doc: unknown flag {bad}\n'):
            raise AssertionError(result)


def check_sequence_cards(compiler, sdk):
    pairs = {
        "std/str": ("split_byte(s str, ch byte) Vec<str> uses alloc", "split_by(s str, sep byte) SplitByte"),
        "std/collections": ("Deque<T>.to_vec() vec.Vec<T> uses alloc", "Deque<T>.iter() DequeIter<T>"),
    }
    result = run(compiler, sdk, "doc", "--compact", *pairs)
    if result.returncode or result.stderr:
        raise AssertionError(result)
    for card in result.stdout.strip().split("\n\n"):
        head, sep, tail = card.partition("More names.")
        module, *lines = head.splitlines()
        if not sep or module not in pairs or len(card.encode()) > 1620:
            raise AssertionError(card)
        remaining = tail.splitlines()[1:]
        for sig in pairs.pop(module):
            receiver, _, name = sig.partition("(")[0].rpartition(".")
            group = receiver.partition("<")[0] + ": "
            rows = [row for row in remaining if row.strip().startswith(group)] if receiver else remaining[:1]
            if lines.count("  " + sig) != 1 or any(name in row.split() for row in rows):
                raise AssertionError((sig, card))
    if pairs:
        raise AssertionError(pairs)


def check_budget(compiler, sdk, local):
    def doc(*args, error='', root=local):
        result = run(compiler, root, 'doc', *args)
        if error:
            if result.returncode != 2 or result.stdout or error not in result.stderr:
                raise AssertionError(result)
        elif result.returncode or result.stderr:
            raise AssertionError(result)
        return result.stdout

    module = 'std/budget_api'
    empty = 'std/budget_empty'
    source = ''.join(f'fetch{i}(label str="λ") str: label\n' for i in range(12))
    (local / 'budget_api.qq').write_text(source + 'a() {}\n', encoding='utf-8')
    (local / 'budget_empty.qq').write_text('_internal() {}\n', encoding='utf-8')
    heading = module + '\n'
    rows = [f'  fetch{i}(label str = "λ") str\n' for i in range(12)] + ['  a()\n']
    whole = heading + ''.join(rows)
    size = str(len(whole.encode()))
    if doc('-b', size, module) != whole or doc('--all', module, '--bytes', size) != whole:
        raise AssertionError(whole)
    # Crossing 9 changes the size of the continuation itself.
    for k in (0, 8, 9):
        page = heading + rows[k] + f'--after {k + 1}\n'
        limit = len(page.encode())
        args = '--after', str(k), module, '--compact', '-b'
        if doc(*args, str(limit)) != page:
            raise AssertionError(page)
        doc(*args, str(limit - 1), error=f'Try -b {limit}.')
    # A short last row takes fewer bytes than a continuation.
    tail = heading + ''.join(rows[-2:])
    limit = len(tail.encode())
    if doc(module, '--after', '11', '-b', str(limit)) != tail:
        raise AssertionError(tail)
    doc(module, '-b', str(limit - 1), '--after', '11', error=f'Try -b {limit}.')
    last = doc('--all', empty)
    if doc('-b', str(len(last.encode())), module, empty, '--after', '13') != last:
        raise AssertionError(last)
    first = whole + '--after 13\n'
    if doc('-b', str(len(first.encode())), module, empty) != first:
        raise AssertionError(first)
    large = str(2**64 - 1)
    if doc('-b', large, 'std/vec', root=sdk) != doc('--all', 'std/vec', root=sdk):
        raise AssertionError('Lost a receiver annotation')
    for args, message in (
        (('-b',), 'missing value'), (('--bytes', '0'), 'positive byte count'),
        (('-b', str(2**64)), 'unsigned integer'), (('--after', '1'), 'requires -b'),
        (('-b', '300', '--bytes', '4'), 'duplicate'), (('-b', '20', '--after', '-1'), 'unsigned integer'),
        (('-b', '200', '--after', '14'), 'exceeds'), (('-b', '300', 'std/fs.open'), 'module names'),
    ):
        doc(module, *args, error=message)


def check_query(compiler, sdk, local):
    root = local / 'ranked'
    root.mkdir(exist_ok=True)
    (root / 'cards.qq').write_text(
        '/// Pick the next λ ticket.\nfetch() uint: 3\n'
        'struct Ticket: value uint\nTicket.get() uint: value\n'
        'fetch_ticket() Ticket: Ticket{2}\n_private() uint: 0\n')
    (root / 'front.qq').write_text(
        'pub import std/cards: Ticket, fetch\n'
        '/// Fetch a ticket.\nnext() uint: fetch()\n')
    (root / 'back.qq').write_text('fetch() uint: 1\n')

    def doc(*args, error='', library=root):
        p = run(compiler, library, 'doc', *args)
        if error:
            if p.returncode != 2 or p.stdout or error not in p.stderr:
                raise AssertionError(p)
        elif p.returncode or p.stderr:
            raise AssertionError(p)
        return p.stdout

    def expected(query, mods=(), library=root):
        p = run(compiler, library, 'find', '--all', '--json', query)
        if p.returncode or p.stderr:
            raise AssertionError(p)
        rows = []
        for h in json.loads(p.stdout):
            if mods and h['mod'] not in mods:
                continue
            name = h.get('doc', f"std/{h['mod']}.{h['name']}")
            context = '  ' + h['context'] if 'context' in h else ''
            rows.append(f"{name}  {h['sig']}{context}\n")
        if not rows:
            raise AssertionError(query)
        return rows

    for query in ('fetch', 'ticket', '.get()', 'value', 'std/front', 'std/front.fetch()'):
        if doc('--query', query) != ''.join(expected(query)):
            raise AssertionError(query)
        mods = ('front', 'cards')
        rows = expected(query, mods)
        if doc('--compact', 'front', '--query', query, 'std/cards') != ''.join(rows):
            raise AssertionError((query, rows))
    rows = expected('fetch', ('front',))
    first = rows[0] + '--after 1\n'
    if doc('--query', 'fetch', '-b', str(len(first.encode())), 'front') != first:
        raise AssertionError(first)
    if doc('front', '--query', 'fetch', '--after', '1', '-b', '512') != ''.join(rows[1:]):
        raise AssertionError(rows)
    if doc('front', '--query', 'fetch_ticket') != 'No public matches.\n':
        raise AssertionError('Dependency declarations must stay out of the selection')
    if doc('--query', 'private', 'std/cards') != 'No public matches.\n':
        raise AssertionError('Private declarations must stay out of the selection')
    for args, msg in [(('--query',), 'missing value'), (('--query', ' '), 'search terms'),
                      (('--query', '-h'), 'search terms'), (('-b', '--help'), 'unsigned integer'),
                      (('--query', 'get', '--query', 'value'), 'duplicate'),
                      (('--query', 'get', 'std/front.fetch'), 'module names')]:
        doc(*args, error=msg)
    if doc('--query', 'std/fs.write_atomic()', library=sdk) != ''.join(expected('std/fs.write_atomic()', library=sdk)):
        raise AssertionError('The SDK query disagrees with find')
    # The local basename and the selected SDK file share a loader namespace.
    local_file = local / 'front.qq'
    local_file.write_text('fetch() str: "local"\n')
    qualified = 'std/front.fetch()'
    if doc('--query', qualified, str(local_file)) != 'No public matches.\n':
        raise AssertionError('An SDK selector matched a local file')
    for pair in [(str(local_file), 'std/front'), ('std/front', str(local_file))]:
        if doc('--query', qualified, *pair) != ''.join(expected(qualified)):
            raise AssertionError(pair)
    for query in ('front.fetch()', 'fetch()'):
        a, b = (doc('--query', query, *pair) for pair in
                ((str(local_file), 'std/front'), ('std/front', str(local_file))))
        if a != b or 'front.fetch  fetch() str' not in a or 'std/front.fetch  fetch() uint' not in a:
            raise AssertionError((query, a, b))
    extra = local / 'second'
    extra.mkdir(exist_ok=True)
    second = extra / 'front.qq'
    second.write_text('fetch() byte: 1\n')
    both = doc('--query', 'fetch()', str(local_file), str(second))
    if (both != doc('--query', 'fetch()', str(second), str(local_file)) or
            not all(f'{p}.fetch  ' in both for p in (local_file, second))):
        raise AssertionError(both)
    (root / 'other.qq').write_text('front() uint: 0\n')
    if doc('--query', 'std/front', 'other') != 'No public matches.\n':
        raise AssertionError('A module outside the selection became a function name')
    # Use the SDK selected by the source project, even from another directory.
    manifest = local / 'qq.toml'
    manifest.write_text('std = "ranked"\n')
    try:
        selected = run(compiler, '', 'doc', '--query', qualified, 'std/front', cwd=local)
        if selected.returncode or selected.stderr or selected.stdout != ''.join(expected(qualified)):
            raise AssertionError(selected)
        other = local / 'another'
        (other / 'elsewhere').mkdir(parents=True)
        (other / 'qq.toml').write_text('std = "elsewhere"\n')
        scoped = run(compiler, '', 'doc', '--query', 'std/front', str(root / 'other.qq'), cwd=other)
        if scoped.returncode or scoped.stderr or scoped.stdout != 'No public matches.\n':
            raise AssertionError(scoped)
    finally:
        manifest.unlink()
    doc('--query', '-b', '100', error='search terms')
    (root / 'invalid.qq').write_text('broken(\n')
    bad = run(compiler, root, 'doc', '--query', 'fetch')
    if bad.returncode != 1 or bad.stdout or 'qq doc: cannot parse module: invalid.qq' not in bad.stderr:
        raise AssertionError(bad)


def check(qq, qqc, sdk, root):
    seed = seed_copy(root, qqc, forward_to=qq)
    local = root / 'local'
    local.mkdir()
    (local / 'route.qq').write_text('literal() uint: 2\nanother() uint: 7\n')
    (local / 'route.literal').write_text('literal_marker() uint: 3\n')
    (local / 'route.dotted.qq').write_text('dotted_marker() uint: 4\n')
    queries = ('std/regex.Regex.find_from', 'std/fs.write_atomic', 'std/regex.Regex.find_all')
    help_page = run(qq, sdk, 'help', 'doc')
    if not (help_page.returncode == 0 and 'qq doc [--compact] std/<mod>.<symbol>' in help_page.stdout):
        raise AssertionError(help_page)
    missing = 'std/regex.Regex.command_does_not_exist'
    for compiler in (qq, seed):
        check_option_delimiter(compiler, sdk, root / (compiler.name + '-option-delimiter'))
        check_budget(compiler, sdk, local)
        with tempfile.TemporaryDirectory(dir=local) as ranked:
            check_query(compiler, sdk, Path(ranked))
        check_lookup_hint(compiler, sdk)
        check_sequence_cards(compiler, sdk)
        check_generic_thread_safety(compiler, sdk, local)
        check_generic_module_identity(compiler, local)
        for symbols in ((queries[0],), queries):
            plain = run(compiler, sdk, 'doc', *symbols)
            for pos in range(len(symbols) + 1):
                compact = run(compiler, sdk, 'doc', *symbols[:pos], '--compact', *symbols[pos:])
                if not (plain.returncode == compact.returncode == 0):
                    raise AssertionError((compiler, plain, compact))
                if not (plain.stdout == compact.stdout and not compact.stderr and 'Signature:' in compact.stdout):
                    raise AssertionError(compact)
        builtin = 'builtin/assert'
        malformed = 'std/regex.Regex<>.find_from'
        hits = queries[0], builtin, queries[1], queries[0]
        expected = run(compiler, sdk, 'doc', *hits)
        if not (expected.returncode == 0 and not expected.stderr):
            raise AssertionError(expected)
        batch = (missing, hits[0], hits[1], malformed, *hits[2:])
        diagnostics = ''.join(f'qq doc: public symbol not found: {name}\n' for name in (missing, malformed))
        for flags in ((), ('--compact',)):
            partial = run(compiler, sdk, 'doc', *flags, *batch)
            if not ((partial.returncode, partial.stdout, partial.stderr) == (2, expected.stdout, diagnostics)):
                raise AssertionError(partial)
            misses = run(compiler, sdk, 'doc', *flags, missing, malformed)
            if not ((misses.returncode, misses.stdout, misses.stderr) == (2, '', diagnostics)):
                raise AssertionError(misses)
            rootless = run(compiler, sdk, 'doc', *flags, malformed, builtin)
            card = run(compiler, sdk, 'doc', builtin).stdout
            if not ((rootless.returncode, rootless.stdout) == (2, f'{builtin}\n{card}')):
                raise AssertionError(rootless)
            if not (rootless.stderr == f'qq doc: public symbol not found: {malformed}\n'):
                raise AssertionError(rootless)
        check_doc_aliases(compiler, sdk, local)
        module, symbol = 'std/regex', queries[0]
        dc = run(compiler, sdk, 'doc', symbol)
        if not (dc.returncode == 0 and not dc.stderr):
            raise AssertionError(dc)
        for flags in ((), ('--compact',)):
            page = run(compiler, sdk, 'doc', *(flags or ('--no-deps',)), module)
            if not (page.returncode == 0 and not page.stderr):
                raise AssertionError(page)
            rows = {module: page.stdout + '\n', symbol: f'{symbol}\n{dc.stdout}'}
            for args in ((module, symbol), (symbol, module), (module, missing, symbol, module + ".qq")):
                mixed = run(compiler, sdk, 'doc', *flags, *args)
                expected = ''.join(rows[a] for a in args if a in rows)
                if not (mixed.returncode == (2 if missing in args else 0)):
                    raise AssertionError(mixed)
                if not (mixed.stdout == expected):
                    raise AssertionError(mixed)
                err = f'qq doc: public symbol not found: {missing}\n' if missing in args else ''
                if not (mixed.stderr == err):
                    raise AssertionError(mixed)
        for args in (('--all', queries[0]), (queries[0], '--all')):
            invalid = run(compiler, sdk, 'doc', '--compact', *args)
            if not (invalid.returncode == 2 and not invalid.stdout and 'expands module cards' in invalid.stderr):
                raise AssertionError(invalid)
        for name, marker in (('route.literal', 'literal_marker'), ('route.dotted.qq', 'dotted_marker')):
            literal = run(compiler, local, 'doc', 'std/' + name, '--compact')
            if not (literal.returncode == 0 and not literal.stderr and marker in literal.stdout):
                raise AssertionError(literal)
        exact = run(compiler, local, 'doc', 'std/route.literal')
        if not (exact.returncode == 0 and 'Signature: literal() uint' in exact.stdout):
            raise AssertionError(exact)
        full_literal = run(compiler, local, 'doc', '--compact', '--all', 'std/route.literal')
        if not (full_literal.returncode == 0 and 'literal_marker' in full_literal.stdout):
            raise AssertionError(full_literal)
        for flags in ((), ('--compact',)):
            mixed = run(compiler, local, 'doc', *flags, 'std/route.literal', 'std/route.another')
            if not (mixed.returncode == 0 and not mixed.stderr):
                raise AssertionError(mixed)
            if not (mixed.stdout.index('literal_marker(') < mixed.stdout.index('Signature: another() uint')):
                raise AssertionError(mixed)
        output = run(compiler, local, 'doc', 'route.qq', '-o', '--compact', cwd=local)
        if not (output.returncode == 0 and 'literal()' in (local / '--compact').read_text()):
            raise AssertionError(output)
        markdown = (local / '--compact').read_bytes()
        help_output = local / '--help'
        saved = run(compiler, local, 'doc', 'route.qq', '-o', '--help', cwd=local)
        if (saved.returncode, saved.stdout, saved.stderr) != (0, '', '') or not help_output.is_file():
            raise AssertionError(saved)
        if help_output.read_bytes() != markdown:
            raise AssertionError(help_output)
        help_output.unlink()
        after_value = run(compiler, local, 'doc', '-o', '--', '--help', cwd=local)
        if (after_value.returncode, after_value.stdout, after_value.stderr) != (0, help_page.stdout, ''):
            raise AssertionError(after_value)
        (local / '--compact').unlink()
        conflict = run(compiler, local, 'doc', 'route.qq', '-o', '--compact', '--compact', cwd=local)
        if not (conflict.returncode == 2 and not (local / '--compact').exists()):
            raise AssertionError(conflict)
        check_type_cards(compiler, sdk, local)
        check_receiver_notes(compiler, sdk)


def check_type_cards(compiler, sdk, local):
    for args in ((), ("--all",)):
        module = run(compiler, sdk, "doc", "--compact", *args, "std/alloc")
        if not (module.returncode == 0 and not module.stderr):
            raise AssertionError(module)
        if not ("  iface Allocator: try_alloc(size, align) ?bytes\n" in module.stdout):
            raise AssertionError(module)

    types = local / "compact_types.qq"
    types.write_text("""struct Scalar: n uint
enum Event: Stop, Tick(n uint)
struct Held: n uint, _view str
enum Input: Empty, Text(value str)
struct Callback: run fn()
struct Cleanup: n uint
Cleanup.close() uses state: _ = n
extern struct Opaque
struct Slot<T>: value T
""", encoding="utf-8")
    protected = " [field writes require mem]"
    rows = (
        "struct Scalar {n uint} [Send, Sync]",
        "enum Event: Stop Tick(n uint) [Send, Sync]",
        "struct Held {n uint}",
        "enum Input: Empty Text(value str)",
        "struct Callback {run fn()}",
        "struct Cleanup {n uint}" + protected,
        "extern struct Opaque",
        "struct Slot<T> {value T}",
    )
    for args in ((), ("--all",)):
        result = run(compiler, local, "doc", "--compact", *args, "std/compact_types")
        actual = tuple(line.strip() for line in result.stdout.splitlines()[1:-1])
        if result.returncode or result.stderr or actual != rows or "_view" in result.stdout:
            raise AssertionError((rows, result))
    project = run(compiler, sdk, "doc", "--compact", types.name, cwd=local)
    if project.returncode or project.stderr or protected in project.stdout:
        raise AssertionError(project)

    selectors = ("std/sync.Atomic", "std/cell.NoSync", "std/os.ThreadBound", "std/cell.Cell<uint>")
    for args in ((), ("--compact",)):
        result = run(compiler, sdk, "doc", *args, *selectors)
        if not (result.returncode == 0 and not result.stderr):
            raise AssertionError(result)
        snippets = result.stdout.split("\n\n")
        if not (len(snippets) == len(selectors) + 1):
            raise AssertionError(result)
        if not ("Thread safety: Send, Sync\n" in snippets[0] + "\n"):
            raise AssertionError(result)
        if not ("Thread safety: Send\n" in snippets[1] + "\n"):
            raise AssertionError(result)
        if ('Thread safety:' in snippets[2]
                or 'Thread safety: Send for Cell<uint>' not in snippets[3].splitlines()):
            raise AssertionError(result)

    params = ", ".join(f"argument_{i}" for i in range(70)) + " str"
    signature = f"iface Wide: send({params}) bool uses io sync"
    # The oversized type must leave the callable signature visible.
    (local / "wide_iface.qq").write_text(signature + "\ncount(s str) uint: s.len\n", encoding="utf-8")
    limited = run(compiler, local, "doc", "--compact", "std/wide_iface")
    expected = (
        "std/wide_iface\n  iface Wide\n  count(s str) uint\n"
        "qq doc --all std/wide_iface\nqq doc std/wide_iface.Wide\n"
    )
    if (limited.returncode, limited.stderr, limited.stdout) != (0, "", expected):
        raise AssertionError(limited)
    lookup = limited.stdout.splitlines()[-1].split()[-1]
    exact = run(compiler, local, "doc", lookup)
    if exact.returncode or exact.stderr or exact.stdout.splitlines()[:1] != [f"Signature: {signature}"]:
        raise AssertionError(exact)
    whole = run(compiler, local, "doc", "--compact", "--all", "std/wide_iface")
    expected = f"std/wide_iface\n  {signature}\n  count(s str) uint\n"
    if (whole.returncode, whole.stderr, whole.stdout) != (0, "", expected):
        raise AssertionError(whole)


def check_doc_aliases(compiler, sdk, local):
    import os

    with tempfile.TemporaryDirectory(dir=local) as temp:
        root = Path(temp)

        def doc(*args, error=''):
            result = run(compiler, sdk, 'doc', *args, cwd=root)
            if error:
                if result.returncode != 1 or result.stdout or error not in result.stderr:
                    raise AssertionError(result)
                return result.stderr
            if result.returncode or result.stderr or not result.stdout:
                raise AssertionError(result)
            return result.stdout

        for flags in ((), ('--compact',), ('--all',)):
            expected = doc(*flags, 'std/par')
            if doc(*flags, 'par') != expected or doc('par', *flags, 'std/par') != expected:
                raise AssertionError(flags)
        symbol = 'std/par.map'
        if doc('--compact', 'par', symbol, 'std/par') != doc('--compact', 'std/par', symbol):
            raise AssertionError(symbol)
        for paths in (('./par',), ('./par', 'par'), ('par.map',), ('no_sdk_module_here',), ('_gzip_parse',)):
            if 'SDK module' in doc('--compact', *paths, error='error[E001]'):
                raise AssertionError(paths)
        literal = root / 'par'
        literal.mkdir()
        doc('par', error='not a regular file')
        literal.rmdir()
        if os.name != 'nt':
            literal.symlink_to(sdk / 'par.qq')
            doc('par', error='symlinked module rejected')
            literal.unlink()
        literal.write_text('local_choice() uint: 1\n', encoding='utf-8')
        explicit = doc('--compact', 'std/par')
        if 'local_choice() uint' not in doc('--compact', 'par') or not explicit.startswith('std/par\n'):
            raise AssertionError(literal)
        (root / 'std').mkdir()
        literal.rename(root / 'std/par')
        if 'std/par' in doc('par', error='error[E001]'):
            raise AssertionError('literal path suggested as an SDK module')
        if 'local_choice() uint' not in doc('--compact', 'std/par'):
            raise AssertionError(literal)
        shadow = doc('--compact', str(sdk / 'par.qq'))
        if 'qq doc ' in shadow or not shadow.endswith('Use --all for all signatures.\n'):
            raise AssertionError(shadow)
        (root / 'std/par').unlink()
        (root / 'std/par').mkdir()
        if doc('--compact', 'par') != explicit or doc('--compact', 'std/par') != explicit:
            raise AssertionError('SDK directory did not resolve to the module')
        if 'qq doc --compact std/fs std/vec' not in doc('--help'):
            raise AssertionError('missing module example')


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'qqc', 'std'):
        parser.add_argument(f'--{flag}', type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-compact-') as tmp:
        check(args.qq, args.qqc, args.std, Path(tmp))
    print('Compact documentation routing checks passed')
