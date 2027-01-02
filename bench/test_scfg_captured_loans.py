#!/usr/bin/env python3
"""Check which captures remain borrowed across callback invocations."""
import argparse
from pathlib import Path
import tempfile

from scfg_test_args import parse_compilers
from test_scfg_close_projection import ROOT, check


def invocation_cases():
    for mode in ('direct', 'nested', 'method', 'forward', 'interface', 'explicit', 'indirect'):
        for side in ('high', 'low'):
            explicit = mode in ('explicit', 'indirect')
            arg = '*uint' if explicit else ''
            x = 'n *uint' if explicit else ''
            val = 'n' if explicit else ''
            decl = '|n| { p.high++; *n }' if explicit else '|| { p.high++; 1 }'
            head = ['struct Pair: high,low uint', f'struct Task: run Fn({arg}) uint, item const *uint']
            tail = ['main() uint:', ' p=Pair{3,4}', f' f Fn({arg}) uint = {decl}', f' t=Task{{f,&p.{side}}}']
            if mode == 'nested':
                head += ['struct Outer: task Task', 'invoke(o Outer) uint: o.task.run()+*o.task.item']
                tail += [' o=Outer{t}', ' invoke(o)']
            elif mode == 'direct':
                head += ['invoke(t Task) uint: t.run()+*t.item']
                tail += [' invoke(t)']
            else:
                if mode in ('interface', 'indirect'):
                    head += [f'iface Run: invoke({x}) uint']
                head += [f'Task.invoke({x}) uint: run({val})+*item']
                if mode == 'forward':
                    head += ['apply(t Task) uint: t.invoke()']
                    tail += [' apply(t)']
                else:
                    if explicit:
                        tail += [' n=2']
                    recv = 't'
                    if mode in ('interface', 'indirect'):
                        tail += [' r Run=&t']
                        recv = 'r'
                    tail += [' ' + recv + '.invoke(' + ('&n' if explicit else '') + ')']
            lines = head + tail
            yield (f'{mode}_{side}', (('E132', len(lines)),) if side == 'high' else (), '\n'.join(lines) + '\n')


def operand_cases():
    owner = "struct Size: height,width uint"
    setup = ["measure() uint:", " s=Size{5,6}"]
    callback = " adjust Fn() uint = || { s.height++; 1 }"
    for field in ("height", "width"):
        calls = (
            ("argument", [
                owner,
                "call(input const *uint, run Fn() uint) uint: run()+*input", *setup, callback,
                f" call(&s.{field},adjust)",
            ]),
            ("receiver", [
                owner,
                "struct Value: n const *uint", "Value.call(run Fn() uint) uint: run()+*n", *setup,
                callback, f" val=Value{{&s.{field}}}", " val.call(adjust)",
            ]),
            ("indirect", [
                owner,
                "call(run Fn(*uint) uint, input const *uint, count *uint) uint: run(count)+*input",
                *setup, " count=0", " adjust Fn(*uint) uint = |n| { s.height++; *n }",
                f" call(adjust,&s.{field},&count)",
            ]),
        )
        for name, lines in calls:
            expected = (("E132", len(lines)),) if field == "height" else ()
            yield f"{name}_operand_{field}", expected, "\n".join(lines) + "\n"


def record_copy_cases():
    records = ["import std/str", "struct Reader: text str", "struct Pair: left,right Reader"]
    method = "Reader.run(cb Fn() uint uses alloc) uint uses alloc: cb()+text.len"
    declarations = [*records, method, "struct Boxed: pair Pair"]
    copy = "select(x *Pair): x.left=x.right"
    saved = ["select(x *Pair):", " saved=x.right", " x.left.text=saved.text"]
    outer_copy = "select(x *Boxed): x.pair.left=x.pair.right"
    setup = ["sample(flag bool) uint uses alloc:", ' a=str.buf_from("a")', ' b=str.buf_from("b")']
    nested = [' h=Boxed{Pair{Reader{""},Reader{b.as_str()}}}', " h.pair.left.text=a.as_str()"]
    direct = [' h=Pair{Reader{""},Reader{b.as_str()}}', " h.left.text=a.as_str()"]
    inner = " select(&h.pair)"
    outer = " select(&h)"
    returned = [
        'pair_of(x str) Pair: Pair{Reader{x},Reader{""}}',
        "replace(p *Pair,x str): *p=pair_of(x)",
    ]
    joined = [" h=pair_of(a.as_str())", ' if flag: h.left.text=""', " p=&h"]
    stored = [
        " x=a.as_str()", " h=Pair{Reader{},Reader{}}", " replace(&h,x)",
        " h.right=Reader{x}", " r=&h",
    ]
    # Both inputs follow the last inline slot. The named call evaluates one through a helper.
    parameters = ",".join(f"v{i}" for i in range(62)) + " uint,"
    values = "0," * 62
    sibling = [
        *records, method, "struct Envelope: pair Pair,tag Reader",
        "assemble(first,second str) Pair: Pair{wrapElement(first),Reader{second}}",
        "wrapElement(source str) Reader: Reader{source}",
        "relay(text str) str: text",
        f"update({parameters}dst,prior *Envelope,one,two str):", " dst.tag=prior.tag",
        " dst.pair=assemble(second=relay(two),first=one)", *setup,
        " first=a.as_str()", " second=b.as_str()",
        " current=Envelope{}", " previous=Envelope{}",
        f" update({values}&current,&previous,first,second)", " addr=&current.pair",
    ]
    for owner in ("a", "b"):
        projected = f' h.pair.left.run(|| {{ {owner}.push("z"); 1 }})'
        local = f' chosen.run(|| {{ {owner}.push("z"); 1 }})'
        plain = f' h.left.run(|| {{ {owner}.push("z"); 1 }})'
        calls = (
            ("local", [copy], nested, [inner, " chosen=h.pair.left", local]),
            ("outer", [outer_copy], nested, [outer, projected]),
            ("inner", [copy], nested, [inner, projected]),
            ("direct", [copy], direct, [outer, plain]),
            ("saved", saved, direct, [outer, plain]),
        )
        for name, helper, fields, call in calls:
            lines = [*declarations, *helper, *setup, *fields, *call]
            expected = (("E132", len(lines)),) if owner == "b" else ()
            yield f"record_copy_{name}_{owner}", expected, "\n".join(lines) + "\n"
        selected = f' r.left.run(|| {{ {owner}.push("z"); 1 }})'
        through_pointer = (
            ("joined", joined, f' p.left.run(|| {{ {owner}.push("z"); 1 }})'),
            ("stored", stored, selected),
            ("nested", [*nested, " r=&h.pair"], selected),
        )
        for name, body, call in through_pointer:
            lines = [*declarations, *returned, *setup, *body, call]
            expected = (("E132", len(lines)),) if owner == "a" else ()
            yield f"record_receiver_{name}_{owner}", expected, "\n".join(lines) + "\n"
        lines = [*sibling, f' addr.left.run(|| {{ {owner}.push("delta"); 1 }})']
        expected = (("E132", len(lines)),) if owner == "a" else ()
        yield f"record_named_{owner}", expected, "\n".join(lines) + "\n"
    for field in ("left", "right"):
        lines = [
            *records, "iface Read: run(cb Fn() uint uses alloc) uint uses alloc", method,
            "read(r *Reader,cb Fn() uint uses alloc) uint uses alloc: cb()+r.text.len",
            "sample() uint uses alloc:", ' b=str.buf_from("x")',
            ' pair=Pair{Reader{"a"},Reader{"b"}}', f" pair.{field}.text=b.as_str()",
            " p=&pair.left", ' read(p,|| { b.push("z"); 1 })',
        ]
        expected = (("E132", len(lines)),) if field == "left" else ()
        yield f"record_argument_{field}", expected, "\n".join(lines) + "\n"


CASES = (
    *invocation_cases(),
    *operand_cases(),
    *record_copy_cases(),
    *(
        ("projected_" + field, [("E132", 9)] if field == "height" else [],
         f"""struct Size: height,width uint
struct Work: run Fn() uint, value const *uint
apply(w Work) uint: w.run()+*w.value
forward(w Work) uint: apply(w)
measure() uint:
 s=Size{{5,6}}
 adjust Fn() uint = || {{ s.height++; 1 }}
 work=Work{{adjust,&s.{field}}}
 forward(work)
""")
        for field in ("height", "width")
    ),
)


def main():
    compilers, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        for name, expected, source in CASES:
            path = Path(folder) / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            for compiler in compilers:
                sites = check(compiler, path, False, frontend_ok=True)
                if sites != tuple(expected):
                    raise AssertionError((name, compiler, sites, expected))
    print(f"Captured loans passed {len(CASES)}/{len(CASES)} {mode} cases")


if __name__ == "__main__":
    main()
