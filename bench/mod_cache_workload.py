"""Generate a fixed module graph for the incremental compiler benchmark."""
from dataclasses import dataclass
import hashlib
import os
from pathlib import Path


@dataclass(frozen=True)
class Workload:
    entry: str
    edited_file: str
    before: bytes
    after: bytes
    run_args: tuple[str, ...]
    output: tuple[bytes, bytes]
    contains_output: bool = False


SELFHOST = Workload(
    'selfhost/src/main.qq', 'selfhost/src/help.qq',
    b'Print the qq compiler version.', b'Write the qq compiler version.',
    ('help', 'version'), (b'Print the qq compiler version.', b'Write the qq compiler version.'),
    contains_output=True,
)

_GROUPS = 32
_LEAVES = 16
_FUNCTIONS = 20
_MASK = 65535
_BEFORE = b'  val += 719\n'
_AFTER = b'  val += 725\n'


def note_source(fingerprint, name, data):
    for part in (os.fsencode(name), data):
        fingerprint.update(len(part).to_bytes(8, 'little'))
        fingerprint.update(part)


def _body(add, rot, bump):
    return f''' val=n
 if (n&1)==0:
  val += {add}
 else:
  val ^= {bump}
 mixed=val^{rot}
 shifted=mixed>>3
 (mixed+shifted)&65535

'''


def _run(value, add, rot, bump):
    val = value + add if (value & 1) == 0 else value ^ bump
    mixed = val ^ rot
    return (mixed + (mixed >> 3)) & _MASK


def _chain(names):
    return ''.join(f'import {name}\n' for name in names), ''.join(f' v={name}.apply(v)\n' for name in names)


def generate(work: Path):
    tree = work / 'generated'
    tree.mkdir()
    files = {}
    original = edited = 2  # The executable path and one test argument.
    for i in range(_GROUPS * _LEAVES):
        parts = []
        for j in range(_FUNCTIONS):
            first = i == j == 0
            add = 719 if first else (i * 19 + j * 7) % 521 + 13
            rot = (i * 37 + j * 11) % 1531 + 1
            bump = (i * 31 + j * 17) % 431 + 9
            parts.append(f'f{j:02d}(n uint) uint:\n' + _body(add, rot, bump))
            original = _run(original, add, rot, bump)
            edited = _run(edited, 725 if first else add, rot, bump)
        parts.append('apply(n uint) uint:\n v=n\n')
        parts.extend(f' v=f{j:02d}(v)\n' for j in range(_FUNCTIONS))
        parts.append(' v\n')
        files[f'p{i:03d}.qq'] = ''.join(parts)
    for g in range(_GROUPS):
        imports, calls = _chain([f'p{i:03d}' for i in range(g * _LEAVES, (g + 1) * _LEAVES)])
        files[f'g{g:02d}.qq'] = imports + '\napply(n uint) uint:\n v=n\n' + calls + ' v\n'
    imports, calls = _chain([f'g{g:02d}' for g in range(_GROUPS)])
    files['main.qq'] = imports + '\nmain() uint uses io alloc:\n v=args_len()\n' + calls + ' io.println(f"{v}")\n 0\n'
    fingerprint = hashlib.sha256()
    for name, source in sorted(files.items()):
        data = source.encode()
        (tree / name).write_bytes(data)
        note_source(fingerprint, name, data)
    outputs = (f'{original}\n'.encode(), f'{edited}\n'.encode())
    if original == edited:
        raise RuntimeError('The generated edit did not change the expected result')
    workload = Workload('generated/main.qq', 'generated/p000.qq', _BEFORE, _AFTER, ('sample',), outputs)
    return workload, dict(generated_qq_files=len(files), generated_qq_lines=sum(s.count('\n') for s in files.values()),
                          generated_sha256=fingerprint.hexdigest())
