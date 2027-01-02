#!/usr/bin/env python3
"""Check which closure arguments can reach global storage."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .safety_cfg_cutover import Case, GateError, ROOT, invoke
    from .scfg_test_args import parse_compilers
else:
    from safety_cfg_cutover import Case, GateError, ROOT, invoke
    from scfg_test_args import parse_compilers


def wide_inputs():
    # Cover the last inline bit and both sides of the explicit slot boundary.
    for count in (63, 64, 65):
        args = ",".join(f"p{i}" for i in range(count))
        params = "uint," * (count - 1) + "const *uint"
        actual = "0," * (count - 1) + "&value"
        signature = f"Fn({params}) uint"
        literal = f"|{args}| *p{count - 1}"
        reader = f"reader() {signature}: {literal}\n"
        prefix = "mut tick=3\n"
        setup = "run() uint:\n value=7\n read=reader()\n"
        call = f"read({actual})\nmain(): _=run()\n"
        yield f"wide_reader_{count}", prefix + reader + setup + " " + call

        if count != 65:
            continue
        parameter = f"run(read {signature}) uint:\n value=7\n @read({actual})\n"
        yield "wide_unresolved", prefix + parameter + "main() int: 0\n"
        # A matching literal does not account for a caller's callback.
        yield "wide_open", prefix + reader + parameter
        other = f"other(k uint):\n f {signature}={literal}+k\n _=f\n"
        reject = setup + " @" + call
        yield "wide_captured", prefix + reader + other + reject
        # The indirect call through a record contributes retention on a later pass.
        inner = "struct Holder: ptr const *uint\ninner() Fn(Holder) uint: |b| *b.ptr\n"
        body = f"{{ f=inner(); f(Holder{{p{count - 1}}}) }}"
        nested = f"reader() {signature}: |{args}| {body}\n"
        yield "wide_nested", prefix + inner + nested + reject


def local_observers():
    yield "copied_reader", """mut spare str
measure(p const *uint,bias uint) uint:
 read=|x const *uint| *x+bias
 copy=read
 copy(p)
main():
 n uint=8
 _=measure(&n,1)
"""
    # Both closures have the same type. Only the writer keeps its argument.
    yield "reader_and_writer", """mut saved ?const *uint
mut fixed uint
measure(p,q const *uint,bias uint) uint uses state:
 read=|x const *uint| *x+bias+fixed
 write=|x const *uint| {
  saved=x
  *x+bias
 }
 n=read(p)
 n+write(q)
main() uses state:
 a uint=8
 _=measure(&a,&fixed,1)
 _=@measure(&fixed,&a,1)
"""
    yield "rebound_reader", """mut saved ?const *uint
mut fixed uint
measure(p const *uint,bias uint) uint uses state:
 f=|x const *uint| *x+bias+fixed
 if bias>0:
  f=|x const *uint| {
   saved=x
   *x+bias
  }
 f(p)
main() uses state:
 n uint=8
 _=@measure(&n,1)
"""


def cases(*, selfhost_only=False):
    if selfhost_only:
        yield from local_observers()
        yield from forwarded_observers()
        yield from wide_inputs()
    yield "captured_scalar", """mut count uint
read() uint:
 value=7
 bias=2
 f=|p *uint| *p+bias
 f(&value)
"""
    start = """mut saved str
read(flag bool) uint uses state:
 data byte[2]=[65,66]
 local=data as str
 bias=2
"""
    prefix = start + """ r Fn(str) uint uses state=|x| x.len+bias
 w Fn(str) uint uses state=|x| { saved=x; x.len+bias }
"""
    yield "same_type", prefix + " f=r\n _=f(local)\n @w(local)\n"
    yield "copied_writer", prefix + " f=w\n w=r\n @f(local)\n"
    yield "reassigned_copy", prefix + " f=r\n f=w\n _=r(local)\n @f(local)\n"
    yield "forwarded", prefix + " f Fn(str) uint uses state=|x| w(x)\n @f(local)\n"
    yield "helper", prefix + """ f Fn(str) uint uses state=|x| width(x)+bias
 _=f(local)
 @w(local)
width(x str) uint: count(x)
count(x str) uint: x.len
"""
    yield "helper_store", prefix + """ f Fn(str) uint uses state=|x| keep(x)+bias
 @f(local)
keep(x str) uint uses state:
 saved=x
 x.len
"""
    yield "helper_output", """mut count uint
keep(p *str,x str) uint:
 *p=x
 x.len
read(out *str) uint:
 data byte[2]=[65,66]
 f=|s str| keep(out,s)
 @f(data as str)
"""
    for name, reader, site in (("read", "x.len+bias", ""), ("save", "{ saved=x; x.len }", "@")):
        yield f"branch_{name}", prefix + f""" f Fn(str) uint uses state=|x| x.len
 if flag: f=|x| {reader}
 {site}f(local)
"""
    yield "loop_assignment", start + """ f Fn(str) uint uses state=|x| x.len
 for _..2:
  _=@f(local)
  f=|x| { saved=x; x.len }
 0
"""
    yield "incoming_assignment", """mut saved str
read(f Fn(str) uint uses state,flag bool) uint uses state:
 data byte[2]=[65,66]
 if flag: f=|x| x.len
 @f(data as str)
"""
    yield "conditional_target", prefix + " f=r\n if flag: f=w\n @f(local)\n"
    yield "loop_target", prefix + " f=r\n for _..2:\n  _=@f(local)\n  f=w\n 0\n"
    yield "conditional_store", start + """ f Fn(str) uint uses state=|x|:
  if flag: saved=x
  x.len
 @f(local)
"""
    yield "observer_loop", start + """ f Fn(str) uint uses state=|x|:
  total=bias
  for i..x.len: total+=x[i]
  total
 f(local)
"""
    # The hidden environment shifts the last argument across the summary word.
    for count in (61, 62, 63):
        params = ",".join(f"k{i}" for i in range(count))
        types = "uint," * count
        sig = f"Fn({types}str) uint uses state=|{params},x|"
        args = "0," * count + "local"
        yield f"wide_{count}", start + f""" r {sig} x.len+bias
 w {sig} {{ saved=x; x.len+bias }}
 _=r({args})
 @w({args})
"""
    yield "managed", """mut saved str
struct Saver: value str
Saver.close() uses state: saved=value
read() uint uses state:
 data byte[2]=[65,66]
 f Fn(str) uint uses state=|x|:
  use record=Saver{value=x}
  x.len
 @f(data as str)
"""
    yield "rebound", """mut saved str
read(other Fn(str) uint uses state,flag bool) uint uses state:
 data byte[2]=[65,66]
 f Fn(str) uint uses state=|x| x.len
 if flag: f=other
 @f(data as str)
"""
    yield "captured_output", """mut count uint
read(out *str) uint:
 data byte[2]=[65,66]
 f=|s str| { *out=s; s.len }
 @f(data as str)
"""

def forwarded_observers():
    # The state effect permits a write. Only the selected reader avoids retaining the input.
    wrapper = """mut saved str
apply(x str,cb Fn(str) uint uses state) uint uses state: cb(x)
read(flag bool) uint uses state:
 data byte[2]=[65,66]
 bias=1
 r Fn(str) uint uses state=|x| x.len+bias
 w Fn(str) uint uses state=|x| { saved=x; x.len }
"""
    yield "apply_copy", wrapper + " f=r\n _=apply(data as str,f)\n @apply(data as str,w)\n"
    yield "apply_backedge", wrapper + " f=r\n for _..2:\n  g=f\n  _=@apply(data as str,g)\n  f=w\n 1\n"
    yield "apply_branch", wrapper + " f=r\n if flag: f=w\n @apply(data as str,f)\n"
    yield "apply_named", wrapper + " apply(cb=r,x=data as str)\n"
    yield "apply_captured", wrapper + " apply(data as str,|x| x.len+bias)\n"
    yield "apply_helper", wrapper + """ f Fn(str) uint uses state=|x| size(x)+bias
 apply(data as str,f)
size(x str) uint: x.len
"""
    yield "apply_store", wrapper.replace(": cb(x)", ":\n saved=x\n cb(x)") + " @apply(data as str,r)\n"


def main():
    binaries, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    with tempfile.TemporaryDirectory(prefix="scfg_closure_globals_") as folder:
        directory = Path(folder)
        for count, (name, marked) in enumerate(cases(selfhost_only=len(binaries) == 1), 1):
            sites = [("E122", line, text.index("@") + 1)
                     for line, text in enumerate(marked.splitlines(), 1) if "@" in text]
            source = marked.replace("@", "")
            path = directory / f"{name}.qq"
            path.write_text(source, encoding="utf-8")
            case = Case(name, "scfg", "check", "err:E122" if sites else "pass", source)
            for binary in binaries:
                rows, _, status = invoke(binary, case, path.name, directory, ROOT, ("--no-cache",), 60,
                                         require_solver_work=True)
                actual = [(row["code"], row["line"], row["col"]) for row in rows]
                if actual != sites or status != int(bool(sites)):
                    raise GateError(f"{name} expected {sites}, got {actual} with {binary}")
    print(f"Closure globals passed {count}/{count} {mode} cases")


if __name__ == "__main__":
    main()
