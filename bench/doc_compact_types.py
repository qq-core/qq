# SPDX-License-Identifier: Apache-2.0
"""Check type cards, receiver notes and generic queries in compact documentation."""

import json
import shlex

from test_introspection import CONST_HELP, RECEIVER_NOTES, card_signatures, run


def check_receiver_notes(compiler, sdk):
    modules = ("std/sync", "std/regex", "std/par", "std/vec")
    readonly, mutating, result, _ = RECEIVER_NOTES
    expected = (
        "  Semaphore.acquire() uses sync" + mutating,
        "  Mutex.guard() MutexGuard uses sync" + result,
        "  Regex.close() uses alloc" + mutating,
        "  Regex.find_from(s str, pos) ?Match uses alloc" + readonly,
        "  SharedLock<T>.mutate(f Fn(*T) uses alloc io net sync) uses sync ..f" + readonly,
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

        # Rejection is conclusive for these two different element requirements.
        # Whether a function value uses shared state depends on the caller.
        cases = {
            'Shared<sync.Pool>': 'Shared<sync.Pool> is neither Send nor Sync because its element lacks Send.',
            'Shared<sync.Mutex>': 'Shared<sync.Mutex> is neither Send nor Sync because its element lacks Sync.',
            'SharedLock<sync.Mutex>': 'Thread safety: Send, Sync for SharedLock<sync.Mutex>',
            'Shared<Fn() int>': 'Shared<Fn() int> is neither Send nor Sync because its element lacks Send.',
            'Shared<fn() int>': 'Verify thread safety for Shared<fn() int> with qq check.',
        }
        result = run(compiler, sdk, 'doc', *flags, *(f'std/par.{name}' for name in cases))
        if result.returncode or result.stderr:
            raise AssertionError(result)
        for line, card in zip(cases.values(), result.stdout.strip().split('\n\n'), strict=True):
            notes = [row for row in card.splitlines() if row.startswith(('Thread safety:', 'Verify thread safety'))
                     or ' is neither Send nor Sync' in row]
            if notes != [line]:
                raise AssertionError((line, card))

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
    # Both interface methods and ordinary functions keep their signatures after the data budget fills.
    (local / "wide_iface.qq").write_text(signature + "\ncount(s str) uint: s.len\n", encoding="utf-8")
    expected = f"std/wide_iface\n  {signature}\n  count(s str) uint\n"
    for flags in ((), ("--all",)):
        result = run(compiler, local, "doc", "--compact", *flags, "std/wide_iface")
        if (result.returncode, result.stderr, result.stdout) != (0, "", expected):
            raise AssertionError(result)
    exact = run(compiler, local, "doc", "std/wide_iface.Wide")
    if exact.returncode or exact.stderr or exact.stdout.splitlines()[:1] != [f"Signature: {signature}"]:
        raise AssertionError(exact)
