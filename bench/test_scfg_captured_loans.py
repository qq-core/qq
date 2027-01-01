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


CASES = (
    *invocation_cases(),
    *operand_cases(),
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
