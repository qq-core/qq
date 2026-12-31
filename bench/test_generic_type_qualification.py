#!/usr/bin/env python3
"""Check qualification hints and recovery for imported types."""
import argparse
import json
from pathlib import Path
import subprocess
import tempfile

ROOT = Path(__file__).resolve().parents[1]
SDK = '''import std/owned_map
import std/str
struct Rec: key str.Buf
add(m *OwnedStrMap<uint>, r const *Rec) uses alloc:
 m.set(r.key, 1)
main() uint: 0
'''
MODULES = {
    'bridge.qq': 'pub import left: Boxed\n',
    'relay.qq': 'pub import bridge: Boxed\n',
    'enums.qq': 'pub import variants: Variant\n',
    'left.qq': 'struct Boxed<T>: value T\n',
    'right.qq': 'struct Boxed<T>: data T\n',
    'pair.qq': 'struct Boxed<T,U>: a T, b U\n',
    'if.qq': 'struct IfOnly<T>: v T\n',
    'hy-phen.qq': 'struct Hyphen<T>: v T\n',
    'variants.qq': 'enum Variant<T>: one(v T)\n',
    'private.qq': 'struct _Private<T>: v T\n',
}


def require(condition, detail):
    if not condition:
        raise AssertionError(detail)


def check(work, compilers):
    for rel, source in MODULES.items():
        (work / rel).write_text(source, encoding='utf-8')
    path = work / 'main.qq'
    configs = {'QQ_STD': str(ROOT / 'std'), 'QQ_NO_CACHE': '1'}

    def run(tool, *flags):
        return subprocess.run([tool, 'check', *flags, path.name], cwd=work, env=configs,
                              capture_output=True, text=True, timeout=20)

    def expect(src, codes=(), primary=None, messages=None):
        path.write_text(src, encoding='utf-8')
        twin = None
        for tool in compilers:
            got = run(tool, '--json')
            require(got.returncode == bool(codes) and not got.stderr, (tool, src, got))
            report = json.loads(got.stdout)
            require(report['ok'] == (not codes), (tool, src, report))
            rows = report.get('errors', [])
            for row in rows:
                row.pop('level', None)
            require(tuple(r['code'] for r in rows) == codes, (tool, src, rows, codes))
            if messages is not None:
                require(tuple(r['msg'] for r in rows) == messages, (tool, src, rows))
            if primary:
                line, col, message = primary
                expected = dict(code=codes[0], file=path.name, line=line, col=col, msg=message)
                require(rows[0] == expected, (tool, rows))
                plain = run(tool)
                header = f'{path.name}:{line}:{col}: error[{codes[0]}]: {message}'
                require(plain.returncode == 1 and header in plain.stderr, plain)
            if twin is not None:
                require(twin == rows, (tool, src, twin, rows))
            twin = rows

    def hint(name, module):
        return f"unknown generic type '{name}', qualify as '{module}.{name}'"

    def sdk(src, module='owned_map', extra=(), fixed=()):
        line = next(i for i, s in enumerate(src.splitlines(), 1) if s.startswith('add('))
        expect(src, ('E102', *extra), (line, 5, hint('OwnedStrMap', module)))
        expect(src.replace('*OwnedStrMap<', f'*{module}.OwnedStrMap<'), fixed)

    (work / 'records.qq').write_text('struct Item: n uint\n', encoding='utf-8')
    (work / 'other.qq').write_text('struct Item: x uint\n', encoding='utf-8')
    (work / 'public_api.qq').write_text('pub import records: Item\n', encoding='utf-8')
    signature = 'read(x *Item): _=x\n'
    prefix = 'import records as z\nimport public_api as api\n'
    plain = "unknown type 'Item'"
    expect(prefix + signature, ('E102',), (3, 6, plain + ", qualify as 'api.Item'"))
    expect(prefix + signature.replace('*Item', '*api.Item'))
    expect(prefix + 'import other as z\n' + signature, ('E102',), (4, 6, plain))
    expect('import records\nread():\n v Item\n _=v\n', ('E102',), messages=(plain,))

    # A lowercase array looks like a return type until a lowercase module prefix hides the bracket.
    (work / 'lower.qq').write_text('struct item: n uint\n', encoding='utf-8')
    callback = 'probe(f fn() item[1]): _=f\n'
    expect('import lower\n' + callback, ('E102',), (2, 7, "unknown type 'item'"))
    expect('import lower as API\n' + callback, ('E102',), (2, 7, "unknown type 'item', qualify as 'API.item'"))
    expect('import lower as API\n' + callback.replace('item', 'API.item'))

    # Keep the operators adjacent. Formatting the source would hide a split equality token.
    expect('import left\nid<T>(v T) T: v\n'
           'same(p const *left.Boxed<uint>) bool uses mem:\n'
           ' f=id<left.Boxed<uint>>\n'
           ' p as const *left.Boxed<uint>==p && id<left.Boxed<uint>>==f\n')

    expect('import left\nshift(p const *left.Boxed<uint>) uses mem:\n'
           ' _=p as const *left.Boxed<uint>>>1\n'
           ' p as const *left.Boxed<uint>>>=1\n',
           ('E116', 'E116', 'E114'), messages=('invalid binary operator on pointer type',
                                              'invalid compound assignment operator on pointer type',
                                              'cannot assign to non-place expression'))

    sdk(SDK)
    sdk(SDK.replace('import std/owned_map', 'import std/owned_map as dict'), 'dict')
    sdk(SDK.replace('import std/owned_map', 'import std/owned_map as packed'), 'packed')
    sdk(SDK.replace('import std/owned_map', 'import std/owned_map as z\nimport std/owned_map as a'), 'a')
    sdk(SDK.replace('r.key, 1', 'missing, 1'), extra=('E108',), fixed=('E108',))
    sdk(SDK.replace('r.key, 1', 'r.key, "bad"'), extra=('E116',), fixed=('E116',))
    nested = SDK.replace('r.key, 1', 'r.key, consume(r.key)') + 'consume(key str.Buf) uint uses alloc: key.len\n'
    # The inner call moves the owner borrowed by the first argument.
    nested_codes = ('E132', 'E123')
    sdk(nested, extra=nested_codes, fixed=nested_codes)
    expect('import variants\nf(x *Variant<uint>) uint: 0\n', ('E102',), (2, 3, hint('Variant', 'variants')))
    expect('import variants\nf(x *variants.Variant<uint>) uint: 0\n')
    expect('import left\nf(x *Boxed<Missing>) uint: 0\n', ('E102', 'E102'),
           messages=("unknown type 'Missing'", hint('Boxed', 'left')))
    expect('import left\nmain() uint:\n x Boxed<uint> = .{value: 1}\n 0\n', ('E102',), (3, 2, hint('Boxed', 'left')))
    forward = 'import left\nmain() uint: probe()\nprobe():\n x Boxed<uint> = .{value: 1}\n x.value\n'
    expect(forward, ('E116', 'E102'), messages=(
        "function 'main' must return a value on all paths (add a final value or return one explicitly)",
        hint('Boxed', 'left'),
    ))
    expect(forward.replace('Boxed<', 'left.Boxed<'))
    for head in ('import left: Boxed', 'import left.*', 'import right\nstruct Boxed<T>: own T'):
        expect(head + '\nf(x *Boxed<uint>) uint: 0\n')
    for head, ty, name in (
        ('import left\nimport right', 'Boxed<uint>', 'Boxed'),
        ('import left as same\nimport right as same', 'Boxed<uint>', 'Boxed'),
        ('import right as same\nimport left as same', 'Boxed<uint>', 'Boxed'),
        ('import left as alt\nimport left as same\nimport right as same', 'Boxed<uint>', 'Boxed'),
        ('import left as same\nimport pair as same', 'Boxed<uint>', 'Boxed'),
        ('import left', 'Boxed<uint,bool>', 'Boxed'),
        ('import right', 'right.Other<uint>', 'Other'),
        ('import private', '_Private<uint>', '_Private'),
        ('import "if.qq"', 'IfOnly<uint>', 'IfOnly'),
        ('import "hy-phen.qq"', 'Hyphen<uint>', 'Hyphen'),
    ):
        expect(head + f'\nf(x *{ty}) uint: 0\n', ('E102',),
               (head.count('\n') + 2, 3, f"unknown generic type '{name}'"))
    shadow = 'import left as alt\nimport left as same\nimport pair as same\nf(x *Boxed<uint>) uint: x.value\n'
    expect(shadow, ('E102',), (4, 3, hint('Boxed', 'alt')))
    expect(shadow.replace('*Boxed', '*alt.Boxed'))
    expect('import left: Boxed\nimport right: Boxed\nf(x *Boxed<uint>) uint: 0\n', ('E118',),
           (3, 3, "ambiguous symbol 'Boxed', qualify as 'left.Boxed' or 'right.Boxed'"))

    # The declaration can be visible through several public imports.
    compilers = compilers[:1]
    for head, name, alias in (
        ('import bridge as api', 'Boxed', 'api'),
        ('import left as z\nimport relay as a', 'Boxed', 'a'),
        ('import enums', 'Variant', 'enums'),
        ('import pair as same\nimport bridge as same', 'Boxed', 'same'),
    ):
        src = head + f'\nf(x *{name}<uint>) uint: 0\n'
        expect(src, ('E102',), (head.count('\n') + 2, 3, hint(name, alias)))
        expect(src.replace('*', f'*{alias}.'))
    for head, args in (
        ('import bridge\nimport right', 'uint'),
        ('import bridge as same\nimport pair as same', 'uint'),
        ('import bridge', 'uint,bool'),
    ):
        src = head + f'\nf(x *Boxed<{args}>) uint: 0\n'
        expect(src, ('E102',), (head.count('\n') + 2, 3, "unknown generic type 'Boxed'"))

    # Only a direct pointer cast depends on the first type token after the star.
    for owner in ('left', 'bridge'):
        src = f'import {owner} as api\nf(p *api.Boxed<uint>) *api.Boxed<uint> uses mem: (*Boxed<uint>)p\n'
        tail = "type mismatch: expected '*Boxed<uint>', got '*<err>'"
        expect(src, ('E102', 'E116'), messages=("unknown generic type 'Boxed'", tail))
        upper = src.replace('api', 'Api')
        expect(upper, ('E102', 'E116'), messages=(hint('Boxed', 'Api'), tail))
        expect(upper.replace('(*Boxed', '(*Api.Boxed'))
        nested = src.replace('*', '**')
        expect(nested, ('E102', 'E116'), messages=(hint('Boxed', 'api'), tail.replace('*', '**')))
        expect(nested.replace('(**Boxed', '(**api.Boxed'))

    configs.pop('QQ_STD')
    (work / 'qq.toml').write_text('entry="main.qq"\nsrc="."\nstd="sdk"\n', encoding='utf-8')
    (work / 'sdk').mkdir()
    (work / 'sdk/vec.qq').write_text('struct Vec<T>: n uint\n', encoding='utf-8')
    suffix = ' (SDK fallback in use. Set QQ_STD to the std directory of a trusted matching qq SDK.)'
    src = 'import std/vec as v\nf(x *Vec<uint>) uint: x.n\n'
    expect(src, ('E102',), (2, 3, hint('Vec', 'v') + suffix))
    expect(src.replace('*Vec', '*v.Vec'))
    (work / 'leaf.qq').write_text('struct Vec<T>: value T\n', encoding='utf-8')
    (work / 'api.qq').write_text('pub import leaf: Vec\n', encoding='utf-8')
    src = 'import api\nf(x *Vec<uint>) uint: 0\n'
    expect(src, ('E102',), (2, 3, "unknown generic type 'Vec'" + suffix))
    configs['QQ_STD'] = str(work / 'sdk')
    expect(src.replace(': 0', ': x.n'))


if __name__ == '__main__':
    cli = argparse.ArgumentParser(description=__doc__)
    cli.add_argument('--qq', type=Path, default=ROOT / 'bin/qq')
    cli.add_argument('--qqc', type=Path)
    args = cli.parse_args()
    tools = [str(p.resolve()) for p in (args.qq, args.qqc) if p]
    with tempfile.TemporaryDirectory(prefix='qq-generic-qual-') as td:
        check(Path(td), tools)
    print(f'PASS generic qualification on {len(tools)} compiler(s) and selfhost public imports')
