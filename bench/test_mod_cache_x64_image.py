#!/usr/bin/env python3
"""Check static x86-64 cache replay against independent verified output."""

import argparse
import os
from pathlib import Path
import platform
import shutil
import tempfile

from test_mod_cache_build import Build, change
from test_mod_cache_bundle import ROOT, require
from test_mod_cache_reach import watched


ENTRY = (
    'import core\nmain() uint uses io:\n v=os.argc()\n'
    + ' v=v^3\n' * 512
    + ' (v+core.layout()+core.label()[0] as uint)&255\n'
)
CORE = '''struct Pair: a,b uint
enum Mode: off on
const K=5
width<T>() uint: T.size
layout() uint: Pair.size+(Mode.on as uint)+K+width<uint>()
label() str: "ab"
'''


def same(trial, exit_code, *flags):
    fresh = trial.build(False, '--verify-output', *flags)
    require(fresh[0][0] == 0 and fresh[2] == (exit_code, b'', b''), fresh[0::2])
    cached = trial.build(True, *flags)
    require(fresh == cached, 'cached image differs from fresh verified output')
    return fresh


def stamp(path):
    s = path.stat()
    return s.st_ino, s.st_mtime_ns


def images(trial, ext='x64image'):
    return set(trial.cache.rglob(f'*.{ext}'))


def damage(path):
    data = bytearray(path.read_bytes())
    data[9] ^= 1
    path.write_bytes(data)


def replay(trial):
    change(trial.main, ENTRY)
    change(trial.core, CORE)
    baseline = same(trial, 128)
    require(len(images(trial)) == 1, 'cold build did not write a static x86-64 image record')
    image, = images(trial)
    reach, = trial.cache.rglob('*.xreach')
    reach.unlink()
    saved = image.read_bytes()
    os.utime(image, ns=(0, 0))
    pinned = stamp(image)
    require(trial.build(True) == baseline and not reach.exists() and stamp(image) == pinned,
            'an exact hit ran emission or rewrote the image')

    records = trial.records(pin=True)
    for literal, result in [('cd', 130), ('efg', 132)]:
        change(trial.core, CORE.replace('"ab"', f'"{literal}"'))
        reference = same(trial, result)
        require(not reach.exists() and trial.records() == records, 'edited image changed the baseline graph')
        require(len(images(trial, 'x64edit')) == 1, 'edited variants grew additional image slots')
        edited, = images(trial, 'x64edit')
        os.utime(edited, ns=(0, 0))
        before = stamp(edited)
        require(trial.build(True) == reference and stamp(edited) == before, 'exact edited input missed its image')
        require(trial.build(True, '--verify-output') == reference and stamp(edited) == before,
                'verified build changed the edited image slot')

    # Keep the edited source tag intact and change only the executable.
    intact = edited.read_bytes()
    damage(edited)
    require(trial.build(True) == reference and edited.read_bytes() == intact,
            'a matching source tag skipped edited image validation')

    change(trial.core, CORE)
    require(trial.build(True) == baseline and stamp(image) == pinned and not reach.exists(),
            'returning to the baseline ran emission')
    damage(image)
    require(trial.build(True) == baseline and image.read_bytes() == saved and reach.exists(),
            'damage did not trigger deterministic re-emission')

    text = CORE
    for old, new, result in [('a,b uint', 'c,a,b uint', 136), ('off on', 'on off', 135), ('K=5', 'K=8', 138),
                             ('width<uint>', 'width<byte>', 131)]:
        text = text.replace(old, new)
        change(trial.core, text)
        changed = same(trial, result)
        require(changed != baseline and image.read_bytes() != saved and images(trial) == {image},
                'changed checked inputs reused a previous image or grew slots')
    new = image.read_bytes()
    image.write_bytes(saved)
    require(same(trial, 131) == changed and image.read_bytes() == new,
            'an older graph generation passed the image tag')

    compiler = trial.root / 'other-qq'
    shutil.copy2(trial.compiler, compiler)
    compiler_stamp = compiler.stat()
    with compiler.open('ab') as stream:
        stream.write(b'\nimage identity control\n')
    os.utime(compiler, ns=(compiler_stamp.st_atime_ns, compiler_stamp.st_mtime_ns))
    trial.compiler = compiler
    require(same(trial, 131) == changed and len(images(trial)) == 2, 'compiler image shared an old slot')
    same(trial, 131, '--unchecked')
    require(len(images(trial)) == 3, 'unchecked build shared a checked image')
    before = {p: stamp(p) for p in images(trial) | images(trial, 'x64edit')}
    for flag in ('--verify-output', '-g', '--strip-traps', '--profile', '-lm'):
        require(trial.build(True, flag)[0][0] == 0, f'build failed in {flag} mode')
    require({p: stamp(p) for p in images(trial) | images(trial, 'x64edit')} == before,
            'a verified, instrumented or hosted build used the static image cache')


def live_inputs(trial):
    change(trial.main, ENTRY + "// old\n")
    change(trial.core, CORE)
    manifest = trial.root / 'qq.toml'
    plain = 'name="simple"\nversion="0.1.0"\n'
    change(manifest, plain)
    base = same(trial, 128)
    image, = images(trial)
    saved = stamp(image)
    module = next(trial.cache.rglob('*.qmi'))
    payload = module.read_bytes()
    damage(module)
    require(trial.build(True) == base and module.read_bytes() == payload,
            'a static image hit left a damaged module in the current graph')

    change(trial.core, CORE.replace('"ab"', '"cd"'))
    edited = same(trial, 130)
    overlay, = images(trial, 'x64edit')
    before = stamp(overlay)
    # A bad link setting on a matching image can stop before loading module bodies.
    change(manifest, plain + '[link]\nlibs="m"\n')
    error = trial.build(False)
    require(error[0][0] == 1 and b'link_bad_libs' in error[0][2], error[0])
    require(watched(trial, module, False) == error, 'cached build missed a changed link setting')
    change(trial.root / 'value.c', '/* current link input */\n')
    change(manifest, plain + '[link]\nc_sources=["value.c"]\n')
    trial.compare(status=1)
    change(manifest, plain + '[link]\nlibs=["m"]\n')
    linked = trial.compare(exit_code=130)
    require(linked[1] != edited[1], 'linked output reused the static image')
    change(manifest, plain)
    require(trial.build(True) == edited and stamp(image) == saved and stamp(overlay) == before,
            'restoring an empty link plan did not preserve the static images')

    original = overlay.read_bytes()[-64:-32]
    records = trial.records(pin=True)
    change(trial.main, ENTRY + "// new\n")
    require(same(trial, 130) == edited and overlay.read_bytes()[-64:-32] != original and trial.records() == records,
            'the image tag omitted a second module with a comment edit')


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    args = parser.parse_args()
    if platform.system() != 'Linux' or platform.machine() != 'x86_64':
        print('SKIP static image cache test requires x86-64 Linux')
        return
    with tempfile.TemporaryDirectory(prefix='qq_static_image_') as directory:
        replay(Build(Path(directory).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix='qq_image_inputs_') as directory:
        live_inputs(Build(Path(directory).resolve(), args.qq.resolve()))
    print('PASS static image replay, bounded variants and invalidation')


if __name__ == '__main__':
    main()
