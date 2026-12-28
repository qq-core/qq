#!/usr/bin/env python3
"""Check that nested vector descriptors and their backing expire separately."""
import argparse
from collections import Counter
import json
from pathlib import Path
import tempfile

if __package__:
    from .test_scfg_cutover_gate import ROOT, check
else:
    from test_scfg_cutover_gate import ROOT, check


SETUP = """import std/str
import std/vec
main() uses alloc:
 rows=vec.new<vec.Vec<str.Buf>>()
 first=vec.new<str.Buf>()
 first.push(str.buf_from(\"payload\"))
 rows.push(first)
"""
JOIN = SETUP.replace('main() uses alloc:', 'probe(left bool) uses alloc:') + """ other=vec.new<vec.Vec<str.Buf>>()
 second=vec.new<str.Buf>()
 second.push(str.buf_from("other"))
 other.push(second)
 row=if left: rows.ref_mut(0) else: other.ref_mut(0)
 slot=row.ref_mut(0)
"""
MIXED = SETUP.replace('main() uses alloc:', 'probe(left bool) uses alloc:') + """ direct=vec.new<str.Buf>()
 direct.push(str.buf_from("other"))
"""
CALL = 'main() uses alloc: probe(true)\n'


def mixed(left, right):
    return MIXED + f""" row=if left: {left} else: {right}
 slot=row.ref_mut(0)
"""


def cases():
    yield 'take_keeps_descriptors', SETUP + """ if row=rows.at_mut(0):
  if slot=row.at_mut(0):
   _=slot.take()
   assert(row.len==1)
   assert(slot.len==0)
""", None, None
    yield 'take_expires_string_view', SETUP + """ row=rows.ref_mut(0)
 slot=(*row).ref_mut(0)
 view=(*slot).as_str()
 _=slot.take()
 _=row.len
 _=slot.len
 _=view.len
""", ("E130", 14, 4), (11, 4)
    yield 'pop_expires_inner_slice', SETUP + """ row=rows.ref_mut(0)
 view=(*row).as_slice()
 _=row.pop()
 _=row.len
 _=view.len
""", ("E130", 12, 4), (10, 4)
    yield 'pop_expires_outer_element', SETUP + """ row=rows.ref_mut(0)
 _=rows.pop()
 _=row.len
""", ("E130", 10, 4), (9, 4)
    yield 'close_rejects_borrowed_element', SETUP + """ if row=rows.at_mut(0):
  row.close()
""", ("E123", 9, 3), None
    yield 'copy_length_survives_take', SETUP + """ row=rows.ref_mut(0)
 slot=(*row).ref_mut(0)
 length=(*slot).len
 _=slot.take()
 assert(length==7)
""", None, None
    yield 'reborrow_keeps_descriptors', SETUP + """ row=rows.ref_mut(0)
 alias=&*row
 slot=alias.ref_mut(0)
 _=slot.take()
 assert(alias.len==1)
 assert(slot.len==0)
""", None, None
    yield 'pop_expires_reborrow', SETUP + """ row=rows.ref_mut(0)
 alias=&*row
 _=rows.pop()
 _=alias.len
""", ('E130', 11, 4), (10, 4)
    yield 'join_keeps_descriptors', JOIN + """ _=slot.take()
 assert(row.len==1)
 assert(slot.len==0)
""" + CALL, None, None
    yield 'pop_expires_joined_element', JOIN + """ _=row.pop()
 _=row.len
 _=slot.len
""" + CALL, ('E130', 16, 4), (14, 4)

    nested, direct = 'rows.ref_mut(0)', '&direct'
    for name, branches in [('nested_first', (nested, direct)), ('direct_first', (direct, nested))]:
        yield f'mixed_{name}_take', mixed(*branches) + """ _=slot.take()
 assert(slot.len==0)
""" + CALL, None, None
    yield 'mixed_close_keeps_one_diagnostic', mixed(nested, direct) + " slot.close()\n" + CALL, (
        'E123', 12, 2), None
    for owner in ('rows', 'direct'):
        yield f'mixed_expire_{owner}', mixed(nested, direct) + f""" _={owner}.pop()
 _=slot.len
""" + CALL, ('E130', 13, 4), (12, 4)

    yield 'projected_value_keeps_element', """import std/str
import std/vec

struct Row: values vec.Vec<str.Buf>

main() uses alloc:
 rows=vec.new<Row>()
 values=vec.new<str.Buf>()
 values.push(str.buf_from("inside"))
 rows.push(Row{values})
 row=rows.ref_mut(0)
 slot=row.values.ref_mut(0)
 _=slot.take()
 assert(slot.len==0)
""", None, None
    yield 'projected_pointer_keeps_expiry', """import std/str
import std/vec

struct Row: values *vec.Vec<str.Buf>

main() uses alloc:
 values=vec.new<str.Buf>()
 values.push(str.buf_from("inside"))
 rows=vec.new<Row>()
 rows.push(Row{values=&values})
 row=rows.ref_mut(0)
 slot=row.values.ref_mut(0)
 _=values.pop()
 _=slot.len
""", ('E130', 14, 4), (13, 4)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--stage0', required=True, type=Path)
    parser.add_argument('--selfhost', required=True, type=Path)
    args = parser.parse_args()
    compilers = [args.stage0.resolve(), args.selfhost.resolve()]
    if compilers[0].samefile(compilers[1]):
        parser.error('Stage 0 and Selfhost must be distinct executables')
    (ROOT / 'target').mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(prefix='scfg_element_expiry_', dir=ROOT / 'target') as folder:
        for count, (name, source, site, mutation) in enumerate(cases(), 1):
            path = Path(folder) / f'{name}.qq'
            path.write_text(source)
            first, second = (check(binary, path) for binary in compilers)
            if first != second:
                raise SystemExit(f"{name}: compiler reports differ: {first} vs {second}")
            local, other, signature = first
            expected = Counter([site] if site else [])
            if local != expected or other:
                raise SystemExit(
                    f"{name}: expected {expected}, got {local} and {other} other diagnostics"
                )
            if mutation:
                row = json.loads(next(iter(signature)))
                span = row.get('mutation') or {}
                if (span.get('line'), span.get('col')) != mutation:
                    raise SystemExit(f"{name}: expected mutation at {mutation}, got {span}")
    print(f'Vector element expiry {count}/{count} paired cases passed')


if __name__ == '__main__':
    main()
