#!/usr/bin/env python3
"""Compare saved source resolution with independent Linux release builds."""

import argparse
import hashlib
import os
from pathlib import Path
import platform
import shutil
import tempfile

from test_mod_cache_build import Build, change
from test_mod_cache_bundle import ROOT, require
from test_mod_cache_reach import watched
from test_mod_cache_x64_image import CORE, ENTRY, damage, images, same, stamp

CI_SUITE = "sh"


def replay(trial):
    root = trial.root
    change(root.parent / 'qq.toml', 'name="demo"\nversion="0.1.0"\n')
    sub = root / 'sub'
    sub.mkdir()
    trial.core.unlink()
    core = sub / 'core.qq'
    peer_core = CORE.replace('layout()', 'pkg layout()').replace('+K+', '+peer.value()+')
    change(core, peer_core)
    change(root / 'peer.qq', 'value() uint: 5\n')
    for name in ('first', 'last'):
        change(root / f'{name}.qq', 'value() uint: 0\n')
    entry = 'import first\nimport last\n' + ENTRY.replace('import core', 'import sub/core')
    change(trial.main, entry)
    initial = same(trial, 128)
    records = images(trial, 'x64load')
    require(len(records) == 1, 'expected one saved module resolution')
    record, = records
    original = record.read_bytes()
    pinned = stamp(record)
    require(trial.build(True) == initial and stamp(record) == pinned, 'exact hit changed the resolution')

    # Package visibility can change with every path and source byte unchanged.
    nested = sub / 'qq.toml'
    change(nested, 'name="nested"\nversion="1.0.0"\n')
    failure = trial.compare(status=1)
    require(b'E113' in failure[0][2] and stamp(record) == pinned, 'missed the package boundary')
    nested.unlink()
    require(same(trial, 128) == initial and stamp(record) == pinned, 'package visibility did not recover')

    # Only the set of files in a search directory changes.
    local = sub / 'peer.qq'
    change(local, 'value() uint: 7\n')
    same(trial, 130)
    local.unlink()
    require(same(trial, 128) == initial, 'restoring the implicit peer changed the image')

    # Add two declarations and remove one so later modules start at new offsets.
    first, last = root / 'first.qq', root / 'last.qq'
    change(first, 'extra(x uint) uint: x+1\nadded() uint: extra(3)\nvalue() uint: 0\n')
    change(last, '')
    shifted = same(trial, 128)
    require(record.read_bytes() != original, 'replacement baseline kept stale source digests')
    pinned = stamp(record)
    require(trial.build(True) == shifted and stamp(record) == pinned, 'changed baseline missed twice')

    # Keep the saved resolution but force a parse at the shifted offsets.
    graph = images(trial, 'graph')
    require(graph, 'missing checked baseline')
    for path in graph:
        path.unlink()
    require(same(trial, 128) == shifted, 'lost the shifted module after a graph miss')
    require(stamp(record) == pinned, 'graph recovery changed the saved resolution')

    edited = peer_core.replace('"ab"', r'"\x63de"')
    change(core, edited)
    expected = same(trial, 130)
    overlay, = images(trial, 'x64edit')
    saved, checked = stamp(overlay), trial.records(pin=True)
    # A comment moves the string in the file without moving its line or column.
    annotated = edited.replace('a,b uint', 'a,b uint // pair')
    change(core, annotated)
    require(same(trial, 130) == expected and trial.records() == checked and stamp(overlay) == saved,
            'comment rebuilt the edited string')
    change(core, annotated.replace(r'"\x63de"', r'"\x65de"'))
    same(trial, 132)
    change(core, peer_core)
    require(same(trial, 128) == shifted, 'late edit changed the shifted baseline')

    # Reject a late source after the prefix has taken ownership of an empty file.
    remote = root / 'peer.qq'
    remote.write_bytes(b'\xff')
    trial.compare(status=1)
    change(remote, 'value() uint: missing.name()\n')
    trial.compare(status=1)
    change(remote, 'value() uint: 5\n')
    require(same(trial, 128) == shifted, 'failed replay changed the next build')

    change(first, 'value() uint: 0\n')
    change(last, 'value() uint: 0\n')
    require(same(trial, 128) == initial and record.read_bytes() == original, 'restore changed the resolution')
    damage(record)
    require(trial.build(True) == initial and record.read_bytes() == original, 'failed to repair the resolution')


def alternate(trial, payload=False):
    root = trial.root
    change(root.parent / 'qq.toml', 'name="sample"\nversion="1.0.0"\n')
    sub = root / 'sub'
    sub.mkdir()
    logic = sub / 'logic.qq'
    source = 'step() uint: 1\npkg value() uint: peer.get()+step()\n'
    change(logic, source)
    change(root / 'peer.qq', 'get() uint: 5\n')
    entry = 'import sub/logic\nmain() uint: // entry\n v=0\n' + ' v=v^3\n' * 512 + ' v+logic.value()\n'
    if payload:
        entry += 'read(n uint) uint!bad(uint): fail bad(n)\n'
    change(trial.main, entry)
    base = same(trial, 6)
    record, = images(trial, 'x64load')
    pinned = stamp(record)
    checked = trial.records(pin=True)
    edited = source.replace(': 1', ': 2')
    change(logic, edited)
    expected = same(trial, 7)
    image, = images(trial, 'x64edit')
    require(trial.records() == checked, 'changed the checked graph for a single result')
    graph, = images(trial, 'graph')
    require(stamp(record) == pinned, 'rewrote the module resolution for a result edit')

    # The exact image must also identify the plan that checked the changed module.
    def number(n):
        return n.to_bytes(8, 'little')

    def field(data):
        return number(len(data)) + data

    def digest(data):
        return hashlib.sha256(data).digest()

    def check_tag(*changes):
        delta = digest(b''.join(number(i) + field(hashlib.sha256(text.encode()).hexdigest().encode())
                                for i, text in changes))
        tag = digest(field(b'qq-resolved-edit-v1') + record.read_bytes()[-32:] + delta)
        origin = field(b'qq-x64-static-main-v3') + graph.read_bytes()[-32:] + number(0) + number(1)
        require(image.read_bytes()[-64:-32] == digest(origin + tag), 'missing the checked resolution')

    check_tag((1, edited))
    saved = stamp(record), stamp(image)
    for text, result in ((edited, expected), (source, base), (edited, expected)):
        change(logic, text)
        require(trial.build(True) == result, 'wrong image for a saved source')
        require((stamp(record), stamp(image)) == saved, 'rewrote a saved source or image')

    # A comment in the first file and a new result in the next file share one exact image.
    first, second = entry.replace('// entry', '// start'), source.replace(': 1', ': 3')
    change(trial.main, first)
    change(logic, second)
    result = same(trial, 8)
    require(trial.records() == checked, 'replaced the mixed checked graph')
    check_tag((0, first), (1, second))
    pinned_image = stamp(image)
    require(trial.build(True) == result and stamp(image) == pinned_image, 'replaced the mixed edit')
    require(stamp(record) == pinned, 'replaced the mixed resolution')
    if payload:
        trial.settings['QQ_CLANG_JOBS'] = '2'
        trial.compare('--verify-output', '--receipt', '-', exit_code=8)
        require(trial.records() == checked, 'replaced the verified mixed graph')
        require((stamp(record), stamp(image)) == (pinned, pinned_image), 'verification changed a saved input')
    change(trial.main, entry)
    change(logic, edited)

    # The exact source still needs the current implicit peer.
    change(sub / 'peer.qq', 'get() uint: 8\n')
    same(trial, 10)
    change(sub / 'twin.qq', 'get() uint: 9\n')
    change(logic, edited.replace('peer.get()', 'twin.get()'))
    same(trial, 11)


def parallel(trial):
    flags = ('--verify-output', '--receipt', '-')
    trial.settings['QQ_CLANG_JOBS'] = '2'
    trial.compare(*flags, exit_code=1)
    require(not images(trial, 'x64load'), 'small verified build recorded a resolution')
    if len(os.sched_getaffinity(0)) < 2:
        return
    # Cross the parser worker threshold without adding any reachable calls.
    padding = ''.join(f'item{i}(x uint) uint: (x+{i})&255\n' for i in range(14400))
    change(trial.main, ENTRY + padding)
    change(trial.core, CORE)
    trial.settings['QQ_CLANG_JOBS'] = '1'
    initial = trial.compare(*flags, exit_code=128)
    require(not images(trial, 'x64load'), 'single-worker verification recorded a resolution')
    trial.settings['QQ_CLANG_JOBS'] = '2'
    require(trial.build(True, *flags) == initial, 'job count changed a verified build')
    saved = images(trial, 'x64load')
    require(len(saved) == 1, 'large verified build lost its resolution')
    record, = saved
    require(watched(trial, record, True, *flags) == initial, 'repeated verification changed')
    require(not images(trial), 'verified build saved an image')
    same(trial, 128)
    image, = images(trial)
    require(watched(trial, image, False, *flags) == initial, 'verification reused an image')
    original = record.read_bytes()
    damage(record)
    require(trial.compare(*flags, exit_code=128) == initial, 'resolution recovery changed output')
    require(record.read_bytes() == original, 'verified build missed the damaged resolution')
    change(trial.core, '// changed digest\n' + CORE)
    edited = trial.compare(*flags, exit_code=128)
    require(edited[1] == initial[1] and edited[0][1] != initial[0][1], 'comment edit lost its source digest')

    # The caller verifies the edited module before the worker needs its rows.
    source = 'score(n uint) uint: n+7\n' + padding
    change(trial.main, ENTRY.replace('(v+core.layout()+core.label()[0] as uint)&255', 'core.score(v)'))
    change(trial.core, source)
    same(trial, 8)
    records = trial.records()
    module, = (p for p in images(trial, 'qmi') if b'score(n uint)' in p.read_bytes())
    change(trial.core, source.replace('n+7', 'n+9', 1))
    fresh = trial.build(False, '--verify-output')
    require(fresh[2] == (10, b'', b'') and watched(trial, module, True, once=True) == fresh,
            'sharing the edited module changed the release build')
    require(trial.records() == records, 'the edited module replaced its checked graph')


def redirect(trial):
    # Keep both targets loaded in the same order. Only the manifest changes which one the peer denotes.
    root = trial.root
    for sub in ('red', 'tan', 'sub'):
        (root / sub).mkdir()
    change(root / 'red/item.qq', 'get() uint: 1\n')
    change(root / 'tan/item.qq', 'get() uint: 3\n')
    change(trial.main, 'import red/item as a\nimport tan/item as b\nimport sub/logic\n'
           + 'main() uint:\n v=0\n' + ' v=v^3\n' * 512 + ' v+a.get()+b.get()*2+logic.get()\n')
    for prefix in ('', 'import item\n'):
        change(root / 'sub/logic.qq', prefix + 'get() uint: item.get()\n')
        change(root / 'qq.toml', 'src="red"\n')
        first = same(trial, 8)
        require(len(images(trial, 'x64load')) == 1, 'missing saved peer selection')
        change(root / 'qq.toml', 'src="tan"\n')
        same(trial, 10)
        change(root / 'qq.toml', 'src="red"\n')
        require(same(trial, 8) == first, 'restored peer changed the image')


def labels(root, compiler):
    # Only the source root changes. Both imports must still select the same modules.
    for name in ('lib/shared', 'alt/shared', 'cmd'):
        (root / name).mkdir(parents=True)
    trial = Build(root / 'cmd', compiler)
    change(trial.main, 'import lib/shared/item as a\nimport alt/shared/item as b\n'
           + 'main() uint uses io:\n v=os.argc()\n' + ' v=v^3\n' * 512 + ' a.get(v)+b.get()\n')
    change(root / 'lib/shared/item.qq', 'get(n uint) uint: "x"[n] as uint\n')
    change(root / 'alt/shared/item.qq', 'get() uint: 0\n')
    for src in ('lib', 'alt', 'lib'):
        change(root / 'qq.toml', f'entry="cmd/main.qq"\nsrc="{src}"\n')
        path = b'shared/item.qq' if src == 'lib' else b'lib/shared/item.qq'
        result = trial.compare(exit_code=1, trap=b'qq trap 0x05 (bounds) at ' + path + b':1')
        require(len(images(trial, 'x64load')) == 1, 'missing saved source labels')
        require(trial.build(True) == result, 'a resolution hit changed the trap label')


def sdk(root, compiler):
    binary = root / 'package/bin/qq'
    binary.parent.mkdir(parents=True)
    shutil.copy2(compiler, binary)
    installed = root / 'package/std'
    installed.mkdir()
    change(installed / 'math.qq', '')
    change(installed / 'choice.qq', 'value() uint: 7\n')
    project = root / 'project'
    project.mkdir()
    trial = Build(project, binary)
    del trial.settings['QQ_STD']
    change(project / 'qq.toml', 'name="demo"\nversion="0.1.0"\n')
    change(trial.main, 'import std/choice\nmain() uint:\n v=choice.value()\n'
           + ' v=v^3\n' * 512 + ' v\n')
    skip = '--no-installed-sdk'
    default = same(trial, 7)
    require(len(images(trial, 'x64load')) == 1, 'installed SDK was not saved')
    trial.compare(skip, status=1)
    require(same(trial, 7) == default, 'disabling installed SDK changed the next default build')
    local = project / 'local'
    local.mkdir()
    change(local / 'choice.qq', 'value() uint: 9\n')
    change(project / 'qq.toml', 'name="demo"\nstd="local"\n')
    fallback = same(trial, 9, skip)
    saved = {p: stamp(p) for p in images(trial, 'x64load')}
    require(trial.build(True, skip) == fallback, 'local SDK lookup changed on a hit')
    require({p: stamp(p) for p in images(trial, 'x64load')} == saved, 'local SDK hit rewrote the resolution')
    require(len(saved) == 2, 'SDK modes shared a saved resolution')
    trial.settings['QQ_STD'] = str(installed)
    require(same(trial, 7, skip) == default, 'explicit SDK lost precedence')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        print('SKIP saved module resolution requires x86-64 Linux')
        return
    with tempfile.TemporaryDirectory(prefix='qq_module_load_') as directory:
        root = Path(directory).resolve()
        src = root / 'src'
        src.mkdir()
        replay(Build(src, args.qq.resolve()))
        extra = root / 'alternate/src'
        extra.mkdir(parents=True)
        alternate(Build(extra, args.qq.resolve()))
        shared = root / 'shared/src'
        shared.mkdir(parents=True)
        alternate(Build(shared, args.qq.resolve()), payload=True)
        other = root / 'paths'
        other.mkdir()
        redirect(Build(other, args.qq.resolve()))
        large = root / 'parallel'
        large.mkdir()
        parallel(Build(large, args.qq.resolve()))
        labels(root / 'labels', args.qq.resolve())
        sdk(root, args.qq.resolve())
    print('PASS saved module resolution, implicit peers, SDK selection and parser recovery')


if __name__ == '__main__':
    main()
