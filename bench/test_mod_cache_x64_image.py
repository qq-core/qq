#!/usr/bin/env python3
"""Check static x86-64 cache replay against independent verified output."""

import argparse
import os
from pathlib import Path
import platform
import re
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


def verified_receipt(trial, image):
    graph, = trial.cache.rglob('*.graph')
    for flags in (('--verify-output',), ('--receipt', '-')):
        fresh = trial.build(False, *flags)
        require(fresh[0][0] == 0, fresh[0])
        require(watched(trial, graph, True, *flags) == fresh, 'build bypassed the checked graph')
        require(watched(trial, image, False, *flags) == fresh, 'build read the executable cache')
    flags = ('--verify-output', '--receipt', '-')
    original = trial.compare(*flags, exit_code=128)
    change(trial.core, '// new source digest\n' + CORE)
    edited = trial.compare(*flags, exit_code=128)
    require(edited[1] == original[1] and edited[0][1] != original[0][1],
            'a comment edit should change the receipt and preserve the executable')
    change(trial.core, CORE)


def replay(trial):
    change(trial.main, ENTRY)
    change(trial.core, CORE)
    baseline = same(trial, 128)
    require(len(images(trial)) == 1, 'cold build did not write a static x86-64 image record')
    image, = images(trial)
    verified_receipt(trial, image)
    reach, = trial.cache.rglob('*.xreach')
    reach.unlink()
    saved = image.read_bytes()
    os.utime(image, ns=(0, 0))
    pinned = stamp(image)
    require(trial.build(True) == baseline and not reach.exists() and stamp(image) == pinned,
            'an exact hit ran emission or rewrote the image')

    records = trial.records(pin=True)
    change(trial.core, CORE.replace('K=5', 'K=5 // initial').replace('"ab"', '"gh"'))
    same(trial, 134)
    require(trial.records() == records, 'a shifted string edit replaced the checked graph')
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
    source = '/// Main\n' + ENTRY
    change(trial.main, source + "// old\n")
    change(trial.core, CORE)
    manifest = trial.root / 'qq.toml'
    plain = 'name="simple"\nversion="0.1.0"\n'
    change(manifest, plain)
    base = same(trial, 128)
    image, = images(trial)
    saved = stamp(image)
    change(trial.main, source + "// new\n")
    require(same(trial, 128) == base and stamp(image) == saved and not images(trial, 'x64edit'),
            'a comment consumed the edited image slot')
    change(trial.main, source.replace('/// Main', '/// Entry point') + "// changed\n")
    require(same(trial, 128) == base and stamp(image) == saved and not images(trial, 'x64edit'),
            'a longer comment displaced the original image')
    change(trial.core, CORE.replace('const K=5', 'const K=5 // default'))
    require(same(trial, 128) == base and stamp(image) == saved and not images(trial, 'x64edit'),
            'comments in two modules replaced the checked graph')
    change(trial.core, CORE)
    change(trial.main, source + "// old\n")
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

    change(trial.core, CORE)
    change(trial.main, source.replace('/// Main', '/// Run the program') + "// old\n")
    require(same(trial, 128) == base and stamp(overlay) == before,
            'a comment overwrote a saved code edit')
    change(trial.core, CORE.replace('"ab"', '"cd"'))
    change(trial.main, source + "// old\n")
    require(same(trial, 130) == edited and stamp(overlay) == before,
            'an earlier code edit lost its image after a comment')
    records = trial.records(pin=True)
    change(trial.main, source.replace('/// Main', '/// Run the program') + "// old\n")
    require(same(trial, 130) == edited and stamp(overlay) == before and trial.records() == records,
            'a longer comment hid the cached code edit')
    # A saved edit remains valid across comment changes of either width.
    original = overlay.read_bytes()[-96:-64]
    change(trial.main, source + "// new\n")
    require(same(trial, 130) == edited and stamp(overlay) == before and trial.records() == records,
            'an equal-width comment hid the cached code edit')
    previous = overlay.read_bytes()[-64:-32]
    for title in ('Root', 'Code'):
        # Force a new emission to check both source tags independently.
        overlay.unlink()
        change(trial.main, source.replace('/// Main', f'/// {title}') + "// old\n")
        current = same(trial, 130)
        mixed = overlay.read_bytes()
        require(current == edited and trial.records() == records and mixed[-96:-64] == original,
                'an equal-width doc edit displaced the graph or changed the code-only tag')
        require(mixed[-64:-32] not in (previous, original), 'the image tag omitted the edited doc comment')
        previous = mixed[-64:-32]
        before = stamp(overlay)
        change(trial.main, source + "// old\n")
        require(same(trial, 130) == edited and stamp(overlay) == before,
                'undoing an equal-width doc edit rebuilt the same image')

    wider = source.replace('/// Main', '/// Main entry')
    moved = '\n' + wider
    ordinary = moved.replace('/// ', '//  ')
    semantic = ordinary.replace('v=os.argc()', 'v=os.argc()+1')
    change(trial.main, wider + "// old\n")
    change(manifest, plain + '[link]\nlibs="m"\n')
    change(trial.core, CORE.replace('"ab"', '1234'))
    error = trial.compare(status=1)
    require(b'E116' in error[0][2], 'a link setting hid the error in the edited module')
    change(manifest, plain)
    change(trial.core, CORE.replace('"ab"', '"ij"'))
    prior = overlay.read_bytes()[-64:-32]
    current = same(trial, 136)
    require(trial.records() == records and overlay.read_bytes()[-64:-32] != prior,
            'a wider comment displaced the graph for a new code edit')
    before = stamp(overlay)
    require(trial.build(True) == current and stamp(overlay) == before, 'a new mixed image missed on repeat')
    mixed = overlay.read_bytes()
    change(trial.main, source + "// old\n")
    require(same(trial, 136) == current and stamp(overlay) == before and trial.records() == records,
            'undoing a wider comment rebuilt the same edited image')
    overlay.unlink()
    require(same(trial, 136) == current and trial.records() == records, 'rebuilding the image displaced the graph')
    single = overlay.read_bytes()
    require(single[-96:-64] == mixed[-96:-64] and single[-64:-32] != mixed[-64:-32], 'missing code or source tag')
    for text, label, result in ((moved, 'ef', 132), (ordinary, 'gh', 134), (semantic, 'ij', 137)):
        records = trial.records(pin=True)
        change(trial.main, text + "// old\n")
        change(trial.core, CORE.replace('"ab"', f'"{label}"'))
        same(trial, result)
        require(trial.records() != records, f'changed layout or code shared a checked graph for {label}')


def edit_order(trial):
    leaf = trial.root / 'leaf.qq'
    source = '/// Main\n' + ENTRY.replace('v+core.', 'v+extra()[0] as uint-97+core.') + 'extra() str: "ab"\n'
    core = 'import leaf\n' + CORE.replace('"ab"', 'leaf.text()')
    label = 'text() str: "ab"\n'
    change(trial.main, source)
    change(trial.core, core)
    change(leaf, label)
    same(trial, 128)
    records = trial.records(pin=True)
    for first in (True, False):
        main = source.replace('"ab"', '"ef"') if first else source
        change(trial.main, main)
        change(trial.core, core)
        change(leaf, label if first else label.replace('"ab"', '"cd"'))
        result = 132 if first else 130
        edited = same(trial, result)
        overlay, = images(trial, 'x64edit')
        before = stamp(overlay)
        if not first:
            change(trial.main, main.replace('/// Main', '/// Entry point'))
        change(trial.core, core.replace('const K=5', 'const K=5 // default'))
        require(same(trial, result) == edited and stamp(overlay) == before and trial.records() == records,
                'the order of modules changed which edit was replayed')

    # A missing later module forces recovery after the edited file was loaded.
    change(trial.core, core)
    change(leaf, label)
    current = source.replace('/// Main', '/// Main entry point').replace('"ab"', '"gh"')
    change(trial.main, current)
    tail, = (p for p in images(trial, 'qmi') if label.encode() in p.read_bytes())
    tail.unlink()
    same(trial, 134)
    require(any(current.encode() in p.read_bytes() for p in images(trial, 'qmi')),
            'recovery stored the old comment with the new source digest')


def same_file(trial):
    change(trial.main, ENTRY.replace('v+core.layout()', 'v+core.amount()+core.layout()'))
    source = CORE + '/// Value 3\namount() uint: 3 // old\n'
    change(trial.core, source)
    same(trial, 131)
    records = trial.records(pin=True)
    code = source.replace(': 3 //', ': 7 //')
    change(trial.core, code)
    edited = same(trial, 135)
    image, = images(trial, 'x64edit')
    before = stamp(image)
    original = image.read_bytes()
    for label in ('Count 7', 'Current value 7'):
        change(trial.core, code.replace('Value 3', label))
        require(same(trial, 135) == edited and stamp(image) == before and trial.records() == records,
                'a comment in the edited file displaced a saved integer change')

    image.unlink()
    change(trial.core, code.replace('// old', '// new'))
    require(same(trial, 135) == edited and trial.records() == records, 'a trailing comment changed the graph')
    mixed = image.read_bytes()
    require(mixed[-96:-64] == original[-96:-64] and mixed[-64:-32] != original[-64:-32],
            'missing separate integer and full image tags')
    before = stamp(image)
    change(trial.core, code)
    require(same(trial, 135) == edited and stamp(image) == before, 'comment undo rebuilt a saved integer edit')
    change(trial.core, code.replace('Value 3', 'Count 7').replace('K=5', 'K=8'))
    same(trial, 138)
    require(trial.records() != records, 'a changed constant used the saved integer edit')


def moved_read(trial):
    change(trial.main, ENTRY.replace('v+core.layout()', 'v+core.pick(2, 7)+core.layout()'))
    source = CORE + '/// Value\npick(n,next uint) uint: n\n'
    change(trial.core, source)
    same(trial, 130)
    records = trial.records(pin=True)
    code = source.replace(': n\n', ': next\n')
    change(trial.core, code)
    edited = same(trial, 135)
    image, = images(trial, 'x64edit')
    before = stamp(image)
    moved = code.replace('/// Value', '/// Current value')
    change(trial.core, moved)
    require(same(trial, 135) == edited and stamp(image) == before and trial.records() == records,
            'a longer comment displaced a saved argument read')
    image.unlink()
    require(same(trial, 135) == edited and trial.records() == records,
            'a missing image lost the checked argument read')
    before = stamp(image)
    change(trial.core, code)
    require(same(trial, 135) == edited and stamp(image) == before,
            'undoing a comment rebuilt the recovered read')
    change(trial.core, moved.replace('K=5', 'K=8'))
    same(trial, 138)
    require(trial.records() != records, 'a changed constant used the saved read')


def unused_leaf(trial, *flags, method=False):
    change(trial.main, ENTRY)
    name = 'Pair.adjust' if method else 'adjust'
    call = 'core.Pair{}.adjust(v)' if method else 'core.adjust(v)'
    source = CORE + name + '(x uint) uint: x+4\n'
    change(trial.core, source)
    baseline = same(trial, 128, *flags)
    image, = images(trial)
    before = stamp(image)
    change(trial.core, source.replace('x+4', 'x+5'))
    require(trial.build(False, '--verify-output', *flags) == baseline, 'unused function changed fresh output')
    require(watched(trial, image, True, *flags) == baseline and stamp(image) == before,
            'unused integer edit rebuilt the original image')
    edited, = images(trial, 'x64edit')
    require(edited.stat().st_size == 96, 'unused edit duplicated its original image')
    require(watched(trial, edited, True, *flags) == baseline, 'repeated unused edit missed its image')
    require(watched(trial, image, True, *flags) == baseline, 'unused edit did not check the original image')
    image.unlink()
    require(same(trial, 128, *flags) == baseline and edited.stat().st_size > 96,
            'missing original did not replace the reference with a complete edited image')
    change(trial.main, ENTRY.replace('v+core.layout()', call + '+core.layout()'))
    same(trial, 133, *flags)
    change(trial.core, source)
    same(trial, 132, *flags)


def literal_spelling(trial, string=False):
    if string:
        change(trial.main, ENTRY)
        source = CORE
        values = (r'"\x61b"', r'"a\x62"', r'"\x63b"', r'"c\x62"')
        first, second = 128, 130
        marker = '"ab"'
    else:
        change(trial.main, ENTRY.replace('core.layout()', '(core.value() as uint)'))
        source = CORE + "value() byte: 'a'\n"
        values = (r"'\x6a'", r"'\x6A'", r"'\x6b'", r"'\x6B'")
        first, second = 204, 205
        marker = "'a'"
    original, alternate, changed, saved = [source.replace(marker, literal) for literal in values]
    change(trial.core, original)
    result = same(trial, first)
    records = trial.records(pin=True)
    image, = images(trial)
    before = stamp(image)
    change(trial.core, alternate)
    require(same(trial, first) == result and stamp(image) == before and trial.records() == records
            and not images(trial, 'x64edit'), 'an equivalent literal displaced the original image')
    change(trial.core, source.replace(marker, '"ab"' if string else "'j'"))
    require(same(trial, first) == result and stamp(image) == before and trial.records() == records
            and not images(trial, 'x64edit'), 'a shorter final literal displaced the original image')
    change(trial.core, changed)
    edited = same(trial, second)
    slot, = images(trial, 'x64edit')
    before = stamp(slot)
    change(trial.core, saved)
    require(same(trial, second) == edited and stamp(slot) == before and trial.records() == records,
            'an equivalent literal displaced a saved edit')
    change(trial.core, source.replace(marker, 'r##"cb"##' if string else "'k'"))
    require(same(trial, second) == edited and stamp(slot) == before and trial.records() == records,
            'a different final literal width displaced a saved edit')


def integer_spelling(trial):
    entry = ENTRY.replace('v+core.layout()', 'core.adjust(v)+core.layout()')
    change(trial.main, entry.replace('&255', '&0255'))
    source = '// K\n' + CORE.replace('K=5', 'K=0x0a+0010-10')
    source += 'adjust(x uint) uint: x+0x0a+10-0010-10\n'
    change(trial.core, source)
    original = same(trial, 133)
    image, = images(trial)
    before, records = stamp(image), trial.records(pin=True)
    change(trial.core, source.replace('0x0a', '0x0A'))
    require(same(trial, 133) == original and stamp(image) == before and trial.records() == records
            and not images(trial, 'x64edit'),
            'an equal integer spelling displaced the original image')
    multiple = source.replace('// K', '// Integer').replace('0010', '0x0a').replace('0x0a', '0x0A')
    change(trial.core, multiple)
    require(same(trial, 133) == original and stamp(image) == before and trial.records() == records
            and not images(trial, 'x64edit'),
            'equal integers after a longer comment displaced the original image')
    change(trial.main, entry.replace('&255', '&0xff'))
    require(same(trial, 133) == original and stamp(image) == before and trial.records() == records
            and not images(trial, 'x64edit'),
            'equal integers in two modules displaced the original image')
    change(trial.main, entry.replace('&255', '&0255'))
    change(trial.core, source.replace('"ab"', '"cd"'))
    edited = same(trial, 135)
    slot, = images(trial, 'x64edit')
    saved = stamp(slot)
    change(trial.main, entry.replace('&255', '&0xff'))
    require(same(trial, 135) == edited and trial.records() == records and stamp(slot) == saved,
            'an equal integer in a second module displaced a saved edit')
    change(trial.core, multiple.replace('"ab"', '"cd"'))
    require(same(trial, 135) == edited and trial.records() == records and stamp(slot) == saved,
            'an equal integer on another line displaced a saved edit')
    change(trial.main, entry.replace('&255', '&0255'))
    for last, result, spelling in (('10', 134, '0x0A+11-0x0a'), ('12', 132, '0x0a+11-0x0a')):
        value = source.replace('+10-0010-10', '+11-0010-' + last)
        change(trial.core, value)
        edited, saved = same(trial, result), stamp(slot)
        change(trial.core, value.replace('0x0a+11-0010', spelling))
        require(same(trial, result) == edited and trial.records() == records and stamp(slot) == saved,
                'equivalent integers on an edited line displaced a saved edit')
    change(trial.core, multiple.replace('0x0A', '0x0B', 1))
    same(trial, 134)
    require(trial.records() != records, 'a new constant reused the old spelling')


def moved_line(trial):
    change(trial.main, ENTRY.replace('v+core.layout()', 'v+core.pick(9)+core.layout()'))
    source = CORE + '/// Score\npick(n uint) uint: n*2+3 + 1 // old\n'
    change(trial.core, source)
    same(trial, 150)
    records = trial.records(pin=True)
    code = source.replace('n*2+3', 'n*4+7')
    change(trial.core, code)
    edited = same(trial, 172)
    image, = images(trial, 'x64edit')
    before = stamp(image)
    moved = code.replace('/// Score', '/// Current score').replace('// old', '// result')
    moved = moved.replace('7 + 1', '7\t+ 1')
    change(trial.core, moved)
    require(same(trial, 172) == edited and stamp(image) == before and trial.records() == records,
            'a longer comment displaced two edits on one line')
    change(trial.core, moved.replace('n*4+7', 'n*4+8'))
    require(same(trial, 173) != edited, 'a later token reused the previous result')


def trap_sites(trial):
    prefix = '/// Main\nmain() uint uses io:\n v=os.argc()\n' + ' v=v^3\n' * 512
    source = prefix + ' a uint[1]=[5]\n a[v]\n'
    change(trial.main, source)
    base = trial.compare(exit_code=1, trap=b'bounds) at main.qq:517')
    image, = images(trial)
    saved = stamp(image)
    wider = source.replace('/// Main', '/// Entry point')
    change(trial.main, wider)
    require(trial.build(True) == base and stamp(image) == saved and not images(trial, 'x64edit'),
            'a longer comment displaced an image with unchanged trap locations')
    change(trial.main, '\n' + wider)
    trial.compare(exit_code=1, trap=b'bounds) at main.qq:518')


def escaped_comparison(trial, *flags):
    entry = ENTRY.replace('core.layout()+core.label()[0] as uint', 'core.accepts("green") as uint')
    change(trial.main, entry + 'accept(f fn(uint) uint!bad(uint)): _=f\n')
    table = 'accepts(s str) bool: s in "red","{}","blue"\n'
    for word, keep in ((r'\x62lack', True), ('black', False), ('everblue', False)):
        change(trial.core, table.format(r'\x67reen'))
        same(trial, 2, *flags)
        seed = trial.records(pin=True)
        change(trial.core, table.format(word))
        same(trial, 1, *flags)
        if keep:
            require(trial.records() == seed and images(trial, 'x64edit'), 'escaped comparison lost its graph')
        else:
            require(trial.records() != seed, 'a changed string width reused the comparison graph')


def mir_images(trial):
    def entry(steps):
        return ("import core\nmain() uint uses io:\n v=0\n" + " v+=1\n" * steps
                + " f fn(uint,uint,uint) uint=core.compound\n"
                + " n=os.argc()\n f(n,n+1,n+2)+core.offset()+v%256\n")

    change(trial.main, entry(512))
    source = "compound(a,b,c uint) uint:\n x=120\n x/=a\n x%=b\n x+(35%c)\noffset() uint: 1\n"
    change(trial.core, source)
    manifest = trial.root / 'qq.toml'
    plain = 'name="simple"\nversion="0.1.0"\n'
    change(manifest, plain)
    mir = trial.compare("--mir", exit_code=3)
    require(len(images(trial)) == 1, "missing separate MIR image")
    record, = images(trial)
    graph = trial.records(pin=True)
    direct = trial.compare(exit_code=3)
    require(direct[1] != mir[1], "expected distinct direct and MIR code")
    require(len(images(trial)) == 2, "direct build replaced the MIR image")
    require(watched(trial, record, True, "--mir") == mir and trial.build(True) == direct,
            "direct and MIR image selection changed")

    fresh = trial.build(False, "--mir", "--timings")
    timed = watched(trial, record, False, "--mir", "--timings")
    counts = [re.findall(rb"^mir: ([1-9]\d*) functions$", run[0][2], re.M) for run in (fresh, timed)]
    require(fresh[1:] == timed[1:] == mir[1:] and len(counts[0]) == 1 and counts[0] == counts[1],
            "timed build changed the MIR function count or output")
    change(manifest, plain + '[link]\nlibs=["m"]\n')
    linked = trial.compare("--mir", exit_code=3)
    require(linked[1] != mir[1], "linked MIR build reused the static image")
    change(manifest, plain)
    require(watched(trial, record, True, "--mir") == mir, "restoring the link plan lost the MIR image")

    change(trial.core, source.replace(": 1\n", ": 2\n"))
    edited = trial.compare("--mir", exit_code=4)
    overlay, = images(trial, "x64edit")
    require(watched(trial, overlay, True, "--mir") == edited, "MIR edit missed its image")
    require(trial.compare(exit_code=4)[1] != edited[1] and len(images(trial, "x64edit")) == 2, "shared edited image")
    change(trial.core, source)
    require(trial.build(True, "--mir") == mir and trial.records() == graph, "MIR revert changed the graph")

    # An external declaration or a shorter entry leaves the old images in the directory.
    other, = images(trial) - {record}
    # Four other statements put 507 and 508 increments on either side of the 512 statement limit.
    external = "extern getpid() i32 uses mem\n" + source
    for core, steps, hit in ((external, 512, False), (source, 507, False), (source, 508, True)):
        change(trial.core, core)
        change(trial.main, entry(steps))
        for image, flags in ((record, ("--mir",)), (other, ())):
            fresh = same(trial, 3 + steps % 256, *flags)
            require(watched(trial, image, hit, *flags) == fresh, "wrong image at the entry size limit")


def foreign_membership(trial, *flags):
    entry = ENTRY.replace(' (v+core.layout()+core.label()[0] as uint)&255',
                          ' i=read(v) catch bad(n): n\n a uint[2]=[97,71]\n'
                          ' if core.accepts("green"): return a[i]\n a[0]')
    entry += 'accept(f fn(uint) uint!bad(uint)): _=f\nread(n uint) uint!bad(uint): fail bad(n)\n'
    change(trial.main, entry)
    membership = 's in "red","green","blue"'
    for expr, initial, edited in ((membership, 71, 97), ('s=="green"', 71, 97), ('"green"!=s', 97, 71)):
        table = f'accepts(s str) bool: {expr}\n'
        change(trial.core, table)
        same(trial, initial, *flags)
        seed = trial.records(pin=True)
        for word in ('black', 'ink'):
            change(trial.core, table.replace('green', word))
            result = same(trial, edited, *flags)
            require(trial.records() == seed and images(trial, 'x64edit'), 'a checked string comparison lost its graph')
            image, = images(trial, 'x64edit')
            before = stamp(image)
            require(trial.build(True, *flags) == result and stamp(image) == before, 'comparison image replay missed')

    called = 'accepts(s str) bool: s in "red","green",last()\nlast() str: "blue"\n'
    change(trial.core, called)
    same(trial, 71, *flags)
    seed = trial.records(pin=True)
    change(trial.core, called.replace('green', 'black'))
    same(trial, 97, *flags)
    require(trial.records() != seed, 'a call in the membership list passed the literal check')


def foreign_errors(trial, *flags):
    entry = ENTRY.replace(' (v+core.layout()+core.label()[0] as uint)&255',
                          ' key=read(v) catch bad(n): n\n word=core.describe(key)\n (word[0] as uint)+word.len')
    entry += 'accept(f fn(uint) uint!bad(uint)): _=f\nread(n uint) uint!bad(uint): fail bad(n)\n'
    table = 'describe(k uint) str:\n match k:\n  1: "seven"\n  _: "zero"\n'
    change(trial.main, entry)
    change(trial.core, table)
    same(trial, 120, *flags)
    saved = trial.records(pin=True)
    for word in ('eight', 'two'):
        change(trial.core, table.replace('seven', word))
        result = same(trial, ord(word[0]) + len(word), *flags)
        require(trial.records() == saved and images(trial, 'x64edit'),
                'an unrelated error contract prevented a checked table edit')
        image, = images(trial, 'x64edit')
        before = stamp(image)
        require(trial.build(True, *flags) == result and stamp(image) == before, 'edited image replay missed')

    change(trial.core, table)
    change(trial.main, entry.replace('fail bad(n)', 'fail bad(false)'))
    fresh = trial.build(False, '--verify-output', *flags)
    require(fresh[0][0] == 1 and trial.build(True, *flags) == fresh, 'the edited payload lost its error')
    change(trial.main, entry)
    change(trial.core, table.replace('seven', 'three').replace('zero', 'four'))
    same(trial, 121, *flags)
    require(trial.records() != saved, 'two changed arms reused a single-result proof')

    called = table.replace('"zero"', 'helper()') + 'helper() str: "zero"\n'
    change(trial.core, called)
    same(trial, 120, *flags)
    saved = trial.records(pin=True)
    change(trial.core, called.replace('seven', 'eight'))
    same(trial, 106, *flags)
    require(trial.records() != saved, 'a call in another arm passed the literal table check')


def foreign_payloads(trial, *flags):
    entry = ENTRY.replace('io:', 'io state:').replace(' (v+core.layout()+core.label()[0] as uint)&255', '''
 _=read(v)
 key=handled(v)
 if trace!=2: return 11
 word=core.describe(key)
 (word[0] as uint)+word.len''')
    entry += '''mut trace=0
struct Ticket: id uint
Ticket.close() uses state: trace+=id
read(n uint) uint!lost(Ticket)|empty:
 if n==0: fail empty
 n==2 else fail lost(Ticket{n})
 n
relay(n uint) uint!lost(Ticket): read(n) catch {empty: 31}?
forward(n uint) uint!lost(Ticket): relay(n)?
handled(n uint) uint uses state: forward(n) catch lost(t): t.id
'''
    table = 'describe(k uint) str:\n match k:\n  1: "seven"\n  _: "zero"\n'
    change(trial.main, entry)
    change(trial.core, table)
    same(trial, 120, *flags)
    records = images(trial, 'xpayload')
    require(len(records) == 1, 'a checked program lost its payload visit record')
    record, = records
    original = record.read_bytes()
    seed = trial.records(pin=True)
    for word in ('eight', 'two', 'ten'):
        change(trial.core, table.replace('seven', word))
        if word == 'two':
            record.write_bytes(original[:-1])
        if word == 'ten':
            record.unlink()
        fresh = trial.build(False, '--verify-output', *flags)
        require(fresh[2] == (ord(word[0]) + len(word), b'', b''), fresh[0::2])
        result = trial.build(True, *flags) if word == 'ten' else watched(trial, record, True, *flags)
        require(result == fresh and trial.records() == seed, 'edited payload cleanup or graph changed')
        require(trial.build(True, *flags) == fresh, 'payload image replay changed')
    require(not record.exists(), 'an edit published visits under the original graph')


def call_argument(trial, *flags):
    # A typed error in the caller keeps the registry shared across both modules.
    change(trial.main, """import core
read(n uint) uint!bad(uint): fail bad(n)
main() uint uses io:
 i=read(core.dispatch()) catch bad(n): n
 i
""")
    source = r"""emit(s str) uses io:
 a uint[6]=[2,3,5,7,11,13]
 if a[s.len]>3: io.print(s)
dispatch() uint uses io:
 emit("read\n")
 return 1
"""
    for word, output in ((r'read\n', b'read\n'), (r'load\n', b'load\n'), ('reader', b'')):
        change(trial.core, source.replace(r'read\n', word))
        fresh = trial.build(False, '--verify-output', *flags)
        require(fresh[0][0] == 0 and fresh[2][:2] == (1, output), fresh[0::2])
        require(trial.build(True, *flags) == fresh, 'cached argument differs from verified output')
        if word == r'read\n':
            seed = trial.records(pin=True)
        elif output:
            require(seed and trial.records() == seed, 'fixed-width argument lost its graph')
        else:
            # The source width is unchanged but the decoded text now crosses the bound.
            require(b'(bounds) at core.qq:3' in fresh[2][2], fresh[2])
            require(trial.records() != seed, 'different argument length kept the checked graph')

    # Match by position when a different argument has the very same bytes.
    pair = source.replace("emit(s str)", "emit(prefix,s str)").replace("io.print(s)", "io.print(prefix)\n io.print(s)")
    for first, second in (('"read\\n"', '"read\\n"'), ('label', '"read\\n"'), ('"read\\n"', 'label')):
        local = 'label="read\\n"\n ' if 'label' in (first, second) else ''
        for position in (None, 0, 1):
            args = [first, second]
            output = [b'read\n', b'read\n']
            if position is not None:
                if args[position] == 'label':
                    continue
                args[position] = r'"load\n"'
                output[position] = b'load\n'
            call = local + f'emit({args[0]},{args[1]})'
            change(trial.core, pair.replace(r'emit("read\n")', call))
            fresh = trial.build(False, '--verify-output', *flags)
            require(fresh[2][:2] == (1, b''.join(output)), fresh[0::2])
            require(trial.build(True, *flags) == fresh, 'cached string arguments differ from verified output')
            if position is None:
                seed = trial.records(pin=True)
            else:
                require(seed and trial.records() == seed, 'one changed string in a call lost its graph')


def foreign_integer(trial, *flags):
    entry = ENTRY.replace(' (v+core.layout()+core.label()[0] as uint)&255', ' pick(v|2)')
    entry += '''struct Issue: id uint
via<T>(v T) T: v
select(n uint) uint!bad(Issue):
 k=core.pick(n)
 k<2 else fail bad(Issue{k})
 70+k
forward(n uint) uint!bad(Issue): select(via(n))?
pick(n uint) uint: forward(n) catch bad(t): 90+t.id
'''
    table = 'pick(i uint) uint: i&1\n'
    change(trial.main, entry)
    change(trial.core, table)
    original = same(trial, 71, *flags)
    seed = trial.records(pin=True)
    for mask, expected in (('3', 93), ('16', 70), ('11', 93), ('0', 70), ('1', 71)):
        change(trial.core, table.replace('&1', '&' + mask))
        result = same(trial, expected, *flags)
        require(seed and trial.records() == seed, 'a checked integer edit lost its graph')
        require(trial.build(True, *flags) == result, 'repeated integer edit changed')
    require(original == result, 'integer reversion changed the original image')
    change(trial.core, table.replace('&1', '&3 // changed'))
    same(trial, 93, *flags)
    require(trial.records() != seed, 'an additional source change reused the original graph')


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
    with tempfile.TemporaryDirectory(prefix='qq_image_order_') as directory:
        edit_order(Build(Path(directory).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix='qq_same_file_') as directory:
        same_file(Build(Path(directory).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix='qq_moved_read_') as directory:
        moved_read(Build(Path(directory).resolve(), args.qq.resolve()))
    for flags in ((), ('--mir',)):
        with tempfile.TemporaryDirectory(prefix='qq_foreign_errors_') as directory:
            foreign_errors(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_foreign_membership_') as directory:
            foreign_membership(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_escaped_comparison_') as directory:
            escaped_comparison(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_foreign_payloads_') as directory:
            foreign_payloads(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_call_argument_') as directory:
            call_argument(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_foreign_integer_') as directory:
            foreign_integer(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_unused_leaf_') as directory:
            unused_leaf(Build(Path(directory).resolve(), args.qq.resolve()), *flags)
        with tempfile.TemporaryDirectory(prefix='qq_unused_method_') as directory:
            unused_leaf(Build(Path(directory).resolve(), args.qq.resolve()), *flags, method=True)
    for string in (False, True):
        with tempfile.TemporaryDirectory(prefix='qq_literal_spelling_') as directory:
            literal_spelling(Build(Path(directory).resolve(), args.qq.resolve()), string)
    with tempfile.TemporaryDirectory(prefix='qq_integer_spelling_') as directory:
        integer_spelling(Build(Path(directory).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix='qq_moved_line_') as directory:
        moved_line(Build(Path(directory).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix='qq_image_sites_') as directory:
        trap_sites(Build(Path(directory).resolve(), args.qq.resolve()))
    with tempfile.TemporaryDirectory(prefix='qq_mir_image_') as directory:
        mir_images(Build(Path(directory).resolve(), args.qq.resolve()))
    print('PASS static image replay, bounded variants and invalidation')


if __name__ == '__main__':
    main()
