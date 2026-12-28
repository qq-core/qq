#!/usr/bin/env python3
# SPDX-License-Identifier: Apache-2.0
"""Check compact documentation routing for SDK symbols and literal sources."""

import argparse
from pathlib import Path
import tempfile

from seed_fixture import seed_copy
from test_introspection import run


def check_lookup_hint(compiler, sdk):
    def doc(*args):
        result = run(compiler, sdk, 'doc', *args)
        if result.returncode or result.stderr:
            raise AssertionError(result)
        return result.stdout

    module, symbol = 'std/fs', 'write_atomic'
    card = doc('--compact', module)
    footer = card.splitlines()[-1]
    expected = f'qq doc {module}.<symbol> or qq doc --compact --all {module}'
    if footer != expected or (symbol not in card.split() and f'{symbol}(' not in card):
        raise AssertionError(card)
    command = footer.partition(' or ')[0].replace('<symbol>', symbol).split()[2:]
    exact = doc(*command)
    signature = f'{symbol}(path, data str, durable bool = false)'
    if (not exact.startswith(f'Signature: {signature}') or 'Effects: alloc io' not in exact
            or 'Error triggers: io, open, write' not in exact):
        raise AssertionError(exact)
    full = doc('--compact', '--all', module)
    if (not any(line.startswith(f'  {signature}') for line in full.splitlines())
            or '<symbol>' in full or 'qq doc --compact --all' in full):
        raise AssertionError(full)

def check(qq, qqc, sdk, root):
    seed = seed_copy(root, qqc, forward_to=qq)
    local = root / 'local'
    local.mkdir()
    (local / 'route.qq').write_text('literal() uint: 2\nanother() uint: 7\n')
    (local / 'route.literal').write_text('literal_marker() uint: 3\n')
    (local / 'route.dotted.qq').write_text('dotted_marker() uint: 4\n')
    queries = ('std/regex.Regex.find_from', 'std/fs.write_atomic', 'std/regex.Regex.find_all')
    help_page = run(qq, sdk, 'help', 'doc')
    assert help_page.returncode == 0 and 'qq doc [--compact] std/<mod>.<symbol>' in help_page.stdout, help_page
    missing = 'std/regex.Regex.command_does_not_exist'
    for compiler in (qq, seed):
        check_lookup_hint(compiler, sdk)
        for symbols in ((queries[0],), queries):
            plain = run(compiler, sdk, 'doc', *symbols)
            for pos in range(len(symbols) + 1):
                compact = run(compiler, sdk, 'doc', *symbols[:pos], '--compact', *symbols[pos:])
                assert plain.returncode == compact.returncode == 0, (compiler, plain, compact)
                assert plain.stdout == compact.stdout and not compact.stderr and 'Signature:' in compact.stdout, compact
        builtin = 'builtin/assert'
        malformed = 'std/regex.Regex<>.find_from'
        hits = queries[0], builtin, queries[1], queries[0]
        expected = run(compiler, sdk, 'doc', *hits)
        assert expected.returncode == 0 and not expected.stderr, expected
        batch = (missing, hits[0], hits[1], malformed, *hits[2:])
        diagnostics = ''.join(f'qq doc: public symbol not found: {name}\n' for name in (missing, malformed))
        for flags in ((), ('--compact',)):
            partial = run(compiler, sdk, 'doc', *flags, *batch)
            assert (partial.returncode, partial.stdout, partial.stderr) == (2, expected.stdout, diagnostics), partial
            misses = run(compiler, sdk, 'doc', *flags, missing, malformed)
            assert (misses.returncode, misses.stdout, misses.stderr) == (2, '', diagnostics), misses
            rootless = run(compiler, sdk, 'doc', *flags, malformed, builtin)
            card = run(compiler, sdk, 'doc', builtin).stdout
            assert (rootless.returncode, rootless.stdout) == (2, f'{builtin}\n{card}'), rootless
            assert rootless.stderr == f'qq doc: public symbol not found: {malformed}\n', rootless
        module, symbol = 'std/regex', queries[0]
        dc = run(compiler, sdk, 'doc', symbol)
        assert dc.returncode == 0 and not dc.stderr, dc
        for flags in ((), ('--compact',)):
            page = run(compiler, sdk, 'doc', *(flags or ('--no-deps',)), module)
            assert page.returncode == 0 and not page.stderr, page
            rows = {module: page.stdout + '\n', symbol: f'{symbol}\n{dc.stdout}'}
            for args in ((module, symbol), (symbol, module), (module, missing, symbol, module + ".qq")):
                mixed = run(compiler, sdk, 'doc', *flags, *args)
                expected = ''.join(rows[a] for a in args if a in rows)
                assert mixed.returncode == (2 if missing in args else 0), mixed
                assert mixed.stdout == expected, mixed
                err = f'qq doc: public symbol not found: {missing}\n' if missing in args else ''
                assert mixed.stderr == err, mixed
        for args in (('--all', queries[0]), (queries[0], '--all')):
            invalid = run(compiler, sdk, 'doc', '--compact', *args)
            assert invalid.returncode == 2 and not invalid.stdout and 'expands module cards' in invalid.stderr, invalid
        full = run(compiler, sdk, 'doc', '--compact', '--all', 'std/regex')
        assert full.returncode == 0 and full.stdout.startswith('std/regex\n') and 'Regex.find_from(' in full.stdout, full
        moved = run(compiler, sdk, 'doc', 'std/regex', '--all', '--compact')
        assert (moved.returncode, moved.stdout, moved.stderr) == (0, full.stdout, ''), moved
        for name, marker in (('route.literal', 'literal_marker'), ('route.dotted.qq', 'dotted_marker')):
            literal = run(compiler, local, 'doc', 'std/' + name, '--compact')
            assert literal.returncode == 0 and not literal.stderr and marker in literal.stdout, literal
        exact = run(compiler, local, 'doc', 'std/route.literal')
        assert exact.returncode == 0 and 'Signature: literal() uint' in exact.stdout, exact
        full_literal = run(compiler, local, 'doc', '--compact', '--all', 'std/route.literal')
        assert full_literal.returncode == 0 and 'literal_marker' in full_literal.stdout, full_literal
        for flags in ((), ('--compact',)):
            mixed = run(compiler, local, 'doc', *flags, 'std/route.literal', 'std/route.another')
            assert mixed.returncode == 0 and not mixed.stderr, mixed
            assert mixed.stdout.index('literal_marker(') < mixed.stdout.index('Signature: another() uint'), mixed
        output = run(compiler, local, 'doc', 'route.qq', '-o', '--compact', cwd=local)
        assert output.returncode == 0 and 'literal()' in (local / '--compact').read_text(), output
        (local / '--compact').unlink()
        conflict = run(compiler, local, 'doc', 'route.qq', '-o', '--compact', '--compact', cwd=local)
        assert conflict.returncode == 2 and not (local / '--compact').exists(), conflict
        check_type_cards(compiler, sdk, local)


def check_type_cards(compiler, sdk, local):
    for args in ((), ("--all",)):
        module = run(compiler, sdk, "doc", "--compact", *args, "std/alloc")
        assert module.returncode == 0 and not module.stderr, module
        assert "  iface Allocator: try_alloc(size, align) ?bytes\n" in module.stdout, module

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
        assert result.returncode == 0 and not result.stderr, result
        snippets = result.stdout.split("\n\n")
        assert len(snippets) == len(selectors) + 1, result
        assert "Thread safety: Send, Sync\n" in snippets[0] + "\n", result
        assert "Thread safety: Send\n" in snippets[1] + "\n", result
        assert all("Thread safety:" not in snippet for snippet in snippets[2:]), result

    params = ", ".join(f"argument_{i}" for i in range(70)) + " str"
    signature = f"iface Wide: send({params}) bool uses io sync"
    # The oversized type must leave the callable signature visible.
    (local / "wide_iface.qq").write_text(signature + "\ncount(s str) uint: s.len\n", encoding="utf-8")
    limited = run(compiler, local, "doc", "--compact", "std/wide_iface")
    expected = (
        "std/wide_iface\n  iface Wide\n  count(s str) uint\n"
        "Full type declarations via qq doc std/wide_iface.<type> or qq doc --compact --all std/wide_iface\n"
    )
    if (limited.returncode, limited.stderr, limited.stdout) != (0, "", expected):
        raise AssertionError(limited)
    lookup = limited.stdout.splitlines()[-1].partition(" or ")[0].split()[-1].replace("<type>", "Wide")
    exact = run(compiler, local, "doc", lookup)
    if exact.returncode or exact.stderr or exact.stdout.splitlines()[:1] != [f"Signature: {signature}"]:
        raise AssertionError(exact)
    whole = run(compiler, local, "doc", "--compact", "--all", "std/wide_iface")
    expected = f"std/wide_iface\n  {signature}\n  count(s str) uint\n"
    if (whole.returncode, whole.stderr, whole.stdout) != (0, "", expected):
        raise AssertionError(whole)


if __name__ == '__main__':
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'qqc', 'std'):
        parser.add_argument(f'--{flag}', type=lambda value: Path(value).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-doc-compact-') as tmp:
        check(args.qq, args.qqc, args.std, Path(tmp))
    print('Compact documentation routing checks passed')
