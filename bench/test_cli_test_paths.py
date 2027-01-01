#!/usr/bin/env python3
"""Check explicit roots and directory discovery through both test entrypoints."""

import argparse
from collections import Counter
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile

from direct_host import direct_runner
from seed_fixture import seed_copy


def require(ok, detail='unexpected test directory results'):
    if not ok:
        raise AssertionError(detail)


def put(path, text):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding='utf-8')


def explicit_siblings(root, sdk, run, cases, stage0):
    put(root / 'data' / 'answer.qq', 'value() uint: 42\ntest "imported": assert(false)\n')
    put(root / 'first.qq', 'import data/answer\ntest "same": assert(answer.value()==42)\n')
    put(root / 'last.qq', 'test "same": assert(true)\ntest "fail": assert(false)\n')
    put(root / 'plain.qq', 'value() uint: 0\n')
    paths = ('last.qq', 'plain.qq', 'first.qq')
    same = [('last.qq', 'same', True), ('first.qq', 'same', True)]
    failed = [('last.qq', 'fail', False)]

    def batches(*args, **kwargs):
        yield run(*args, **kwargs)
        if stage0:
            yield run('--shared-image', *args, **kwargs)

    require(cases(run(*paths, '-k', 'same', target='native'), passed=2) == same)
    for result in batches(*paths, '-k', 'same'):
        require(cases(result, passed=2) == same, result)
    for result in batches(*paths, '--fail-only'):
        require(cases(result, passed=2, failed=1) == failed, result)
    for result in batches(*paths, 'first.qq', '-k', 'same'):
        require(cases(result, passed=2) == same, result)

    # The second file has no import. Neither argument order can make the nested module visible.
    put(root / 'absent.qq', 'test "same": assert(answer.value()==42)\n')
    put(root / 'broken.qq', 'test "syntax": assert(\n')
    put(root / 'unresolved.qq', 'import answer\ntest "same": assert(answer.value()==42)\n')
    for bad in ('absent.qq', 'unresolved.qq', 'broken.qq'):
        alone = run(bad)
        bad_cases = cases(alone, passed=0, failed=1)
        require(alone.stderr and (bad != 'absent.qq' or 'E108' in alone.stderr), alone)
        for order in (('first.qq', bad), (bad, 'first.qq')):
            want = same[1:] + bad_cases if order[0] == 'first.qq' else bad_cases + same[1:]
            for batch in batches(*order):
                require(cases(batch, passed=1, failed=1) == want and batch.stderr == alone.stderr, batch)

    if stage0:
        # A root can observe function numbers, file IDs and literal addresses.
        def ordered(left, right):
            put(root / 'left.qq', left)
            put(root / 'right.qq', right)
            files = ('left.qq', 'right.qq')
            alone = {file: run(file) for file in files}
            for result in alone.values():
                cases(result, passed=1)
            for order in (files, files[::-1]):
                result = run(*order)
                expected = [json.loads(alone[file].stdout)['cases'][0] for file in order]
                require(result.returncode == 0 and json.loads(result.stdout)['cases'] == expected, result)

        callback = 'f() uint: 1\ntest "callback": assert((f as uint)==1)\n'
        ordered(callback, callback)
        # A reflected generic origin records the declaring file before lowering.
        origin = 'struct Box<T>: value T\ntest "origin": assert((Box<uint>.origin_id>>32)==1)\n'
        ordered(origin, origin)
        put(root / 'words.qq', 'first<T>(x T) str: "before"\nlast<T>(x T) str: "repeated"\n')
        ordered('import words\ntest "first": assert(words.last<byte>(1).len==8)\n',
                'import words\ntest "last":\n x=words.first<uint>(1)\n y=words.last<byte>(1)\n'
                ' assert((x.ptr as uint)<(y.ptr as uint))\n')

        # Only the second file instantiates a second vtable. A single image installs both
        # before either test runs, with a fresh counter for every case.
        put(root / 'reader.qq', 'iface Reader: value() uint\nstruct Cell<T>: n T\nCell<T>.value() uint: n as uint\n'
            'mut count uint=0\nread<T>(x T) uint uses state:\n count++\n c=Cell<T>{x}\n r Reader=&c\n r.value()+count\n')
        files = ('left.qq', 'right.qq')
        fresh = 'import reader\ntest "fresh": assert(reader.read<uint>(7)==8)\n'
        put(root / files[0], fresh)
        put(root / files[1], fresh + 'test "extra": assert(reader.read<byte>(3)==4)\n')
        isolated = json.loads(run(files[0]).stdout)['cases'][0]
        for order in (files, files[::-1]):
            result = run('--shared-image', *order)
            expected = [(f, name, True) for f in order for name in (['fresh', 'extra'] if f == files[1] else ['fresh'])]
            require(cases(result, passed=3) == expected, result)
            if os.name != 'nt':
                costs = [r['detail'] for r in json.loads(result.stdout)['cases'] if r['name'] == 'fresh']
                require(costs[0] == costs[1] != isolated['detail'], result)
        # A filtered sibling can install a native method with the same call signature.
        # Its presence must never turn a failing interpreter case into a successful skip.
        put(root / files[0], 'import reader\ntest "keep": assert(reader.read<uint>(7)==7)\n')
        put(root / files[1], 'iface Worker: value() uint uses mem sync\nstruct Job: n uint\nwork(x uint): _=x\n'
            'Job.value() uint uses mem sync:\n h=thread_spawn(work,n)\n if h!=0: _=thread_join(h)\n n\n'
            'test "other":\n j=Job{3}\n w Worker=&j\n assert(w.value()==3)\n')
        for order in (files, files[::-1]):
            for flags in ((), ('--release',)):
                result = run('--shared-image', *flags, *order, '-k', 'keep')
                require(cases(result, passed=0, failed=1) == [(files[0], 'keep', False)], result)
                mixed = run('--shared-image', *flags, *order)
                plain = run(*flags, *order)
                require(mixed.returncode == plain.returncode == 1 and mixed.stdout == plain.stdout, mixed)

        # Each 9 MiB global fits alone. Even a filtered sibling occupies the shared arena.
        for module, file, name in zip(('one', 'two'), files, ('keep', 'other')):
            put(root / (module + '.qq'), 'mut _g byte[9437184]\nread() byte uses state: _g[0]\n')
            put(root / file, f'import {module}\ntest "{name}": assert({module}.read()==0)\n')
        for order in (files, files[::-1]):
            for args in (('-k', 'keep'), ()):
                plain = run(*order, *args)
                result = run('--shared-image', *order, *args)
                cases(result, passed=1 if args else 2)
                require(result.stdout == plain.stdout, result)

        # Startup fits. A later stack frame or heap allocation still needs its own headroom.
        for body in ('test "frame":\n data byte[8388608]\n data[7]=19\n assert(data[7]==19)\n',
                     'test "allocate":\n trust:\n  p=alloc(8388608)\n  free(p)\n'):
            put(root / files[1], body)
            for order in (files, files[::-1]):
                result = run('--shared-image', *order)
                cases(result, passed=2)
                require(result.stdout == run(*order).stdout, result)

        # A later fallback must never repeat a previous file creation.
        put(root / files[0], 'import one\ntest "create":\n assert(one.read()==0)\n'
            ' fd=open_fd("once",4,0o600)\n assert(fd>=0&&close_fd(fd as uint)==0)\n')
        result = run('--shared-image', *files)
        cases(result, passed=2)
        require((root / 'once').is_file(), result)

        # An exit status may have the same number as a trap.
        put(root / files[0], 'test "stop": exit(36)\n')
        put(root / files[1], 'test "low byte": exit(256)\n')
        result = run('--shared-image', *files)
        cases(result, passed=1, failed=1)
        require('exit=36' in json.loads(result.stdout)['cases'][0]['detail'], result)

        for result in (run('--shared-image', *files, target='native'), run('--shared-image', '--diff', *files)):
            require(result.returncode == 2 and '--shared-image' in result.stderr, result)

    # Distinct imports with the same stem keep their own bindings in either order.
    put(root / 'other' / 'answer.qq', 'value() uint: 7\n')
    put(root / 'second.qq', 'import other/answer\ntest "same": assert(answer.value()==7)\n')
    for order in (('first.qq', 'second.qq'), ('second.qq', 'first.qq')):
        for result in batches(*order):
            require(cases(result, passed=2) == [(file, 'same', True) for file in order], result)

    # A local file named mock must not hide the SDK guard. Startup code belongs to its own driver.
    put(root / 'mock.qq', 'test "local": assert(true)\n')
    put(root / 'timers.qq', 'import std/mock as timers\ntest "guard":\n'
        ' use c=timers.clock_guard(12,19)\n assert(sys_unix_ms()==12 && clock_ns()==19)\n')
    put(root / 'started.qq', 'mut data uint = _startup()\n_startup() uint: 34\ntest "startup": assert(data==34)\n')
    isolated = [('timers.qq', 'guard'), ('started.qq', 'startup')]
    for file, name in isolated:
        for result in batches('mock.qq', file):
            require(cases(result, passed=2) == [('mock.qq', 'local', True), (file, name, True)], result)

    if stage0:
        # Stage 0 counts initialization in the per-case step budget, even for a literal.
        put(root / 'literal.qq', 'mut data uint = 3\ntest "literal": assert(data==3)\n')
        for order in (('literal.qq', 'mock.qq'), ('mock.qq', 'literal.qq')):
            alone = [json.loads(run(file).stdout)['cases'][0] for file in order]
            combined = run(*order)
            require(combined.returncode == 0 and json.loads(combined.stdout)['cases'] == alone, combined)
        # Inlining an imported helper must preserve the test's step count in either order.
        put(root / 'helper.qq', 'get() uint: path()\npath() uint: mid()\nmid() uint: leaf()\nleaf() uint: 1\n')
        put(root / 'caller.qq', 'import helper\ntest "chain": assert(helper.get()==1)\n')
        alone = run('caller.qq')
        require(cases(alone, passed=1) == [('caller.qq', 'chain', True)], alone)
        for order in (('helper.qq', 'caller.qq'), ('caller.qq', 'helper.qq')):
            batch = run(*order)
            require(batch.returncode == 0 and batch.stdout == alone.stdout, batch)
        result = run(*paths, '-k', 'same', output='--jsonl')
        rows = [json.loads(line) for line in result.stdout.splitlines()]
        require(result.returncode == 0 and rows[-1] == {'summary': True, 'total': 2, 'passed': 2, 'failed': 0}, result)
        require([(r['file'], r['test'], r['ok']) for r in rows[:-1]] == same, result)
    elif os.name != 'nt' and direct_runner('x86_64-linux', sdk.parent, test_driver=True) is not None:
        result = run(*paths, '--verify-output', target='x86_64-linux')
        require(cases(result, passed=2, failed=1) == same[:1] + failed + same[1:], result)
        proof = json.loads(result.stdout)
        require(proof.get('backend_verified') is True and proof.get('verified_drivers') == 1, proof)
        for file, _ in isolated:
            result = run('mock.qq', file, '--verify-output', target='x86_64-linux')
            require(len(cases(result, passed=2)) == 2 and json.loads(result.stdout)['verified_drivers'] == 2, result)


def check(compiler, root, sdk, *, forwarded=None):
    put(root / 'x.qq', 'test "explicit": assert(7==7)\n')
    put(root / 'specs' / 'zeta.qq', 'test "leaf": assert(3==3)\n')
    put(root / 'specs' / 'nested' / 'alpha.qq', 'test "nested": assert(args_len()==0&&arg(0)=="")\n')
    put(root / 'specs' / 'nested.qq', 'test "sibling": assert(4==4)\n')
    put(root / 'specs' / 'ignored.txt', 'unparsed content\n')
    put(root / 'other' / 'hidden.qq', 'test "outside directory": assert(false)\n')

    def run(*args, target='interp', driver=compiler, output='--json'):
        argv = [driver, 'test', output, '--no-cache', '-t', target, *args]
        return subprocess.run(
            argv, cwd=root, env=dict(os.environ, QQ_STD=str(sdk)),
            capture_output=True, text=True, timeout=45,
        )

    def cases(proc, *, passed, failed=0):
        require(proc.returncode == int(failed > 0), proc)
        report = json.loads(proc.stdout)
        require((report['total'], report['passed'], report['failed']) == (passed + failed, passed, failed), proc)
        return [(Path(case['file']).name, case['name'], case['ok']) for case in report.get('cases', [])]

    explicit_siblings(root, sdk, run, cases, forwarded is not None)
    wasm_targets = ('wasm32', 'web') if shutil.which('node') is not None else ()
    expected = [('nested.qq', 'sibling', True), ('alpha.qq', 'nested', True), ('zeta.qq', 'leaf', True)]
    require(cases(run('specs'), passed=3) == expected)
    require(cases(run('specs', target='native'), passed=3) == expected)
    if forwarded is None:
        for target, flags in (('native', ()), ('interp', ()), ('x86_64-linux', ('--doc',)),
                              ('x86_64-linux', ('--trace',)), ('wasm32-wasi', ()), ('riscv32-raw', ())):
            rejected = run('specs', '--verify-output', *flags, target=target)
            require(rejected.returncode == 2 and '--verify-output' in rejected.stderr, rejected)
        targets = ('x86_64-linux', 'aarch64-linux', 'riscv64-linux', 'aarch64', 'x86_64-windows', *wasm_targets)
        for target in targets:
            if target in wasm_targets or direct_runner(target, sdk.parent, test_driver=True) is not None:
                name, chosen = ('leaf', expected[2:]) if target in wasm_targets else ('nested', expected[1:2])
                actual = run('specs', '-k', name, '--verify-output', '--release', target=target)
                require(cases(actual, passed=1) == chosen, actual)
                proof = json.loads(actual.stdout)
                require(proof.get('target') == target and proof.get('release') is True, proof)
                require(proof.get('backend_verified') is True and proof.get('verified_drivers') == 1, proof)
                no_match = run('specs', '-k', 'absent', '--verify-output', target=target)
                require(cases(no_match, passed=0) == [], no_match)
                proof = json.loads(no_match.stdout)
                require(proof.get('verified_drivers') == 0 and not proof.get('backend_verified'), proof)
    require(cases(run('x.qq', 'specs', 'specs/nested', 'specs/zeta.qq'), passed=4) == [
        ('x.qq', 'explicit', True), *expected,
    ])
    require(cases(run('specs', '-k', 'nested'), passed=1) == expected[1:2])

    put(root / 'specs' / 'beta.qq', 'test "reported failure": assert(false)\n')
    if forwarded is None:
        put(root / 'pair.qq', 'test "first": assert(true)\ntest "second": assert(true)\n')
        put(root / 'invalid.qq', 'bad() int: "wrong type"\n')
        for target in ('x86_64-linux', 'aarch64-linux', 'riscv64-linux', *wasm_targets):
            if target not in wasm_targets and direct_runner(target, sdk.parent, test_driver=True) is None:
                continue
            # Keep the native argv check separate from the Wasm driver checks.
            specs = ('specs/nested.qq', 'specs/zeta.qq', 'specs/beta.qq') if target in wasm_targets else ('specs',)
            drivers = 4 if target in wasm_targets else 5
            actual = run('pair.qq', *specs, '-g', '--verify-output', target=target)
            observed = cases(actual, passed=drivers, failed=1)
            chosen = [case for case in expected if target not in wasm_targets or case[1] != 'nested']
            require(Counter(observed) == Counter([
                ('pair.qq', 'first', True), ('pair.qq', 'second', True),
                ('beta.qq', 'reported failure', False), *chosen,
            ]), actual)
            proof = json.loads(actual.stdout)
            require(proof.get('release') is False and proof.get('backend_verified') is True, proof)
            require(proof.get('verified_drivers') == drivers, proof)
            if target not in wasm_targets:
                require('beta.qq:1' in actual.stderr, actual)
                put(root / 'exits.qq', 'test "printed":\n eputs("qq trap 0x05")\n exit(7)\n'
                                       'test "real": assert(false)\n')
                exits = run('exits.qq', '--verify-output', target=target)
                require(cases(exits, passed=0, failed=2) == [
                    ('exits.qq', 'printed', False), ('exits.qq', 'real', False),
                ], exits)
                printed, real = json.loads(exits.stdout)['cases']
                require(printed.get('detail') == 'exit=7' and 'detail' not in real, exits)
            partial = run('pair.qq', 'invalid.qq', '--verify-output', target=target)
            require(len(cases(partial, passed=2, failed=1)) == 3, partial)
            proof = json.loads(partial.stdout)
            require(proof.get('verified_drivers') == 1 and not proof.get('backend_verified'), proof)
    require(cases(run('specs', '--fail-only'), passed=3, failed=1) == [
        ('beta.qq', 'reported failure', False),
    ])
    (root / 'specs' / 'beta.qq').unlink()

    if forwarded is None:
        # Entry selection precedes filtering, even when there is no test driver to verify.
        put(root / 'support.qq', 'pkg main() int: 29\n')
        put(root / 'program.qq', 'import support\n')
        put(root / 'generic.qq', 'main<T>(x T) T: x\n')
        for paths, entry in ((('program.qq',), True), (('generic.qq',), False), (('program.qq', 'generic.qq'), None)):
            result = run(*paths, '--verify-output', target='x86_64-linux')
            require(cases(result, passed=0) == [], result)
            proof = json.loads(result.stdout)
            require(proof['verified_drivers'] == 0 and 'backend_verified' not in proof, proof)
            require(('has_main' not in proof) if entry is None else proof.get('has_main') is entry, proof)

    # An empty requested directory stays distinct from implicit project discovery.
    (root / 'empty.qq').mkdir()
    require(cases(run('empty.qq'), passed=0) == [])
    manifest = run()
    require(manifest.returncode == 2, manifest)

    delegated = forwarded or compiler
    affected = run('--affected', 'nested', 'specs', driver=delegated)
    require(affected.returncode == 2 and 'specify one root file' in affected.stderr, affected)
    workspace = run('--workspace', 'specs', driver=delegated)
    require(workspace.returncode == 2 and 'do not pass explicit files' in workspace.stderr, workspace)

    if os.name != 'nt':
        (root / 'specs' / 'linked-child').symlink_to(root / 'other', target_is_directory=True)
        (root / 'specs' / 'linked.qq').symlink_to(root / 'other' / 'hidden.qq')
        (root / 'linked').symlink_to(root / 'specs', target_is_directory=True)
        require(cases(run('specs'), passed=3) == expected)
        for path in ('linked', 'linked/', 'linked/nested'):
            result = run(path)
            require(result.returncode != 0 and 'alpha.qq' not in result.stdout, result)

    # Explicit arguments keep their existing semantics when a directory is also present.
    require(cases(run(*(['x.qq'] * 4095), 'specs/nested', 'specs'), passed=4) == [
        ('x.qq', 'explicit', True), expected[1], expected[0], expected[2],
    ])

    many = root / 'many'
    many.mkdir()
    for i in range(4096):
        (many / f't{i}.qq').touch()
    limit = run('many', 'specs/nested')
    require(limit.returncode == 2 and not limit.stdout and '4096' in limit.stderr, limit)

    # A file beneath the last allowed directory is visible before deeper directories fail.
    boundary = (root / 'deep').joinpath(*(['d'] * 64))
    put(boundary / 'last.qq', 'test "depth boundary": assert(1==1)\n')
    require(cases(run('deep'), passed=1) == [('last.qq', 'depth boundary', True)])
    (boundary / 'd').mkdir()
    limit = run('x.qq', 'deep')
    require(limit.returncode == 2 and not limit.stdout and '64 levels' in limit.stderr, limit)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    for flag in ('qq', 'qqc', 'std'):
        parser.add_argument(f'--{flag}', type=lambda arg: Path(arg).resolve(), required=True)
    args = parser.parse_args()
    with tempfile.TemporaryDirectory(prefix='qq-test-paths-') as directory:
        root = Path(directory).resolve()
        forwarded = seed_copy(root / 'forwarding', args.qqc, forward_to=args.qq)
        check(args.qq, root / 'selfhost', args.std)
        print('selfhost test directory discovery passed')
        check(args.qqc, root / 'stage0', args.std, forwarded=forwarded)
        print('stage0 test directory discovery passed')


if __name__ == '__main__':
    main()
