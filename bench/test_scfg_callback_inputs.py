# SPDX-License-Identifier: Apache-2.0
"""Check when a callback can retain an incoming view."""
import argparse
from pathlib import Path
import tempfile

if __package__:
    from .cases import Case
    from .safety_cfg_cutover import ROOT, invoke
    from .scfg_test_args import parse_compilers
else:
    from cases import Case
    from safety_cfg_cutover import ROOT, invoke
    from scfg_test_args import parse_compilers


def forwarding():
    # Both parameters have the same type. Only one is the original reader.
    pair = """leaf(read,other Fn(const **uint) bool uses io net,p const **uint) bool uses ..read ..other: {body}
step(p const **uint,x,y Fn(const **uint) bool uses io net) bool uses ..x ..y: leaf(other=y,p=p,read=x)
check(supplied Fn(const **uint) bool uses io net) bool uses ..supplied:
 value uint=1
 ptr=&value
 return step(y=supplied,x=|_|true,p=&ptr)
"""
    for name, body, line in [
        ("named_reader", "read(p)&&read(p)", None),
        ("named_sibling", "other(p)", 6),
        ("named_both", "read(p)&&other(p)", 6),
    ]:
        yield name, pair.format(body=body), line

    method = """struct Gate: on bool
leaf(read Fn(const **uint) bool,p const **uint) bool: read(p)
Gate.accept(p const **uint,read Fn(const **uint) bool) bool: on&&leaf(read,p)
check(flag bool) bool:
 value uint=1
 ptr=&value
 return Gate{flag}.accept(&ptr,|_|true)
"""
    yield "forward_method", method, None
    yield "forward_capture", method.replace("|_|true", "|_|flag"), 7


def cases():
    yield from forwarding()
    yield "method", """import std/vec
test "filter":
 items=vec.new<*uint>()
 items.retain(|_| true)
""", None
    yield "unresolved", """reader() Fn(const **uint) bool: |_| true
run(f Fn(const **uint) bool) bool:
 n uint=3
 ptr=&n
 return f(&ptr)
""", 5
    prefix = """run(g Fn(const **uint) bool) bool:
 n uint=3
 ptr=&n
 return apply(p=&ptr,f=|_| true,g=g)
apply(f Fn(const **uint) bool,p const **uint,g Fn(const **uint) bool) bool:
"""
    for name, body in (
        ("repeated", " return f(p)&&f(p)"),
        ("reassigned", " f=g\n return f(p)"),
        ("addressed", " alias=&f\n *alias=g\n return f(p)"),
        ("conditional", " if f(p): return true\n return g(p)"),
        ("deferred", " defer: _=g(p)\n return f(p)"),
    ):
        yield name, prefix + body + "\n", None if name == "repeated" else 4
    yield "spare_move", prefix + " temp=g\n return f(p)\n", None
    yield "spare_call", prefix + " temp=g\n return f(p)&&temp(p)\n", 4
    yield "selected_move", prefix + " temp=f\n return f(p)\n", 4
    yield "aggregate_call", prefix + " choices=[g]\n return f(p)&&choices[0](p)\n", 4

    yield "callable_elements", """import std/vec
test "retain":
 v=vec.new<Fn(uint) uint>()
 v.retain(|_|true)
""", None

    caller = """struct Indirect: invoke Fn(const **uint) bool
caller(other Fn(const **uint) bool,flag bool) bool:
 local uint=1
 ptr=&local
"""
    relay = caller + """ box=Indirect{other}
 return relay(|_|true,box,&ptr,flag)
relay(pred Fn(const **uint) bool,box Indirect,p const **uint,flag bool) bool:
"""
    closing = """struct Closing: obj Indirect, value const **uint
Closing.close(): _=obj.invoke(value)
"""
    yield "unused", relay + """ return pred(p)&&ask(box,p)
ask(x Indirect,v const **uint) bool: true
""", None
    yield "relay_rebind", relay + """ return pred(p)&&ask(pred,box,p)
ask(cb Fn(const **uint) bool,x Indirect,v const **uint) bool:
 cb=x.invoke
 return cb(v)
""", 6
    yield "cleanup_local", relay + """ own=Closing{box,p}
 return pred(p)
""" + closing, 6
    yield "cleanup_use", relay + """ use own=Closing{box,p}
 return pred(p)
""" + closing, 6
    yield "cleanup_twice", relay + """ return pred(p)&&deeper(box,p)
deeper(b Indirect,v const **uint) bool: perform(b,v)
perform(b Indirect,v const **uint) bool:
 own=Closing{b,v}
 return true
""" + closing, 6
    yield "cleanup_unpack", relay + """ _,n=make(box,p)
 return pred(p)
make(b Indirect,v const **uint) (Closing,uint): (Closing{b,v},1)
""" + closing, 6
    run = closing + """Closing.run(pred Fn(const **uint) bool,p const **uint) bool: pred(p)
"""
    yield "receiver_direct", caller + """ return Closing{Indirect{other},&ptr}.run(|_|true,&ptr)
""" + run, 5
    yield "receiver_local", caller + """ h=Closing{Indirect{other},&ptr}
 return h.run(|_|true,&ptr)
""" + run, 6, 5
    boxed = closing + """Boxed.run(pred Fn(const **uint) bool,p const **uint) bool: pred(p)
"""
    yield "receiver_wrapped", caller + """ return Boxed{Closing{Indirect{other},&ptr}}.run(|_|true,&ptr)
struct Boxed: content Closing
""" + boxed, 5
    yield "receiver_plain", caller + """ return Boxed{Indirect{other},&ptr}.run(|_|true,&ptr)
struct Boxed: obj Indirect,value const **uint
""" + boxed, None
    # A projected receiver leaves its enclosing owner to close at scope exit.
    enclosing = boxed + (
        "struct Shell: leaf Boxed\n"
        "Shell.close(): _=leaf.obj.invoke(leaf.value)\n")
    yield "receiver_projected", (caller +
        " return Shell{Boxed{Indirect{other},&ptr}}.leaf.run(|_|true,&ptr)\n"
        "struct Boxed: obj Indirect,value const **uint\n" + enclosing), 5
    yield "receiver_managed", (caller +
        " use hold=Shell{Boxed{Indirect{other},&ptr}}\n"
        " return hold.leaf.run(|_|true,&ptr)\n"
        "struct Boxed: obj Indirect,value const **uint\n" + enclosing), 6, 5


def main():
    compilers, mode = parse_compilers(argparse.ArgumentParser(description=__doc__))
    (ROOT / "target").mkdir(exist_ok=True)
    passed = total = 0
    with tempfile.TemporaryDirectory(dir=ROOT / "target") as folder:
        state = Path(folder) / "state.qq"
        state.write_text("mut counter=0\n")
        for name, code, line, *bindings in cases():
            source = Path(folder) / (name + ".qq")
            source.write_text(code)
            case = Case(name, "callback", "check", "pass" if line is None else "err:E122", code)
            expected = [] if line is None else [("E122", source.name, line, 9)]
            # The method call and the stored callback at cleanup have separate inputs.
            expected.extend(("E122", source.name, binding, 2) for binding in bindings)
            for binary in compilers:
                total += 1
                rows, _, status = invoke(binary, case, source, ROOT, ROOT, ("--no-cache", str(state)), 30, True)
                actual = [(e["code"], Path(e["file"]).name, e["line"], e["col"]) for e in rows]
                if actual == expected and status == int(bool(expected)):
                    passed += 1
                else:
                    print("FAIL", name, actual, "expected", expected)
    print(f"Callback inputs passed {passed}/{total} {mode} checks")
    return int(passed != total)


if __name__ == "__main__":
    raise SystemExit(main())
