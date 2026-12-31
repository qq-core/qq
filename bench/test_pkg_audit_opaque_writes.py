#!/usr/bin/env python3
"""Check provenance after opaque writes through const views and global addresses."""

import argparse
import json
from pathlib import Path
from tempfile import TemporaryDirectory

from pkg_audit_fixture import AuditProject
from test_pkg_audit_global_storage import _MOUNTS, _run
from test_pkg_audit_routes import ROOT, _RECEIVER_IMPORTS, packages

_ENTRY = """main() uint uses mem state io:
 n=9
 p=&n
 _=a.safe(p)+b.safe(p)+c.safe(p)
 w=[a.make(),a.make(),c.make()]
 """
_AT = "if w[1].x!=7: return 71\n w[1].read(p)\n"


def _method(param, effects, body):
    return f"""iface Set: apply({param}){effects}
struct Setter: tag uint
Setter.apply({param}){effects}:
 {body}
"""


def _deep(last, params="", args="", effects=" uses mem state"):
    chain = [
        f"step{i}({params}){effects}: step{i + 1}({args})\n"
        for i in range(26)
    ]
    return "".join(chain) + f"step26({params}){effects}:\n {last}\n"


def _setter(body, args=""):
    return "h=Setter{1}\n s=(&h) as Set\n s.apply(" + args + ")\n " + body


_SET_GLOBAL = "q=address as *a.R\n *q=b.R{7}"
_ADDRESS = "address=(&w[1]) as uint\n "
_GLOBAL = "mut address uint=0\n"
_NESTED = "struct Addresses: slot uint\nmut saved Addresses=Addresses{0}\n"
_SET_NESTED = "q=saved.slot as *a.R\n *q=b.R{7}"
_SAVED = "saved=Addresses{(&w[1]) as uint}\n "
_CONST_PTR = "dst const *a.R"
_CONST_SLICE = "dst const []a.R"
_REPLACE_PTR = "q=(dst as uint) as *a.R\n *q=b.R{7}"
_REPLACE_SLICE = "q=(dst.ptr as uint) as *a.R\n *q=b.R{7}"
_IDLE = """iface Idle: tick() uses state
struct Keeper: tag uint
Keeper.tick() uses state: _=saved.slot
"""
_BETWEEN = """keeper=Keeper{1}
 idle=(&keeper) as Idle
 idle.tick()
 w[1]=a.make()
 """


def _unknown(kind, param, body, arg, effects, routes, *, callback="replace", extra="", setup=""):
    ty = f"{kind}({param.split(' ', 1)[1]})"
    decl = f"""iface Pick: get(f {ty}) {ty}
struct Picker: tag uint
Picker.get(f {ty}) {ty}: f
{extra}replace({param}){effects}:
 {body}
"""
    call = f"""{setup}h=Picker{{1}}
 picker=(&h) as Pick
 cb=picker.get({callback})
 cb({arg})
 """
    tail = _AT if routes == "abc" else "w[1].read(p)\n"
    action = "write" if routes == "abc" else "read"
    return f"opaque {kind} {action} through {param}{effects}", decl, call + tail, routes


def _adapted():
    ty = "Fn([]byte, const *a.R)"
    decl = f"""iface Pick: get(f {ty}) {ty}
struct Picker: tag uint
Picker.get(f {ty}) {ty}: f
observe(input []byte, dst const *a.R): _=dst
replace(input const []byte, dst const *a.R):
 trust {{ q=(dst as uint) as *a.R; *q=b.R{{7}} }}
"""
    call = f"""unused {ty}=observe
 _=unused
 h=Picker{{1}}
 picker=(&h) as Pick
 cb=picker.get(replace)
 data=[0 as byte]
 cb(data[..],&w[1])
 """
    return "adapted const slice with a second pointer", decl, call + _AT, "abc"


def _fallible(kind, write):
    # The return representation is shared. Only the second signature can write.
    ty = kind + "(const *a.R) uint!"
    decl = f"""iface Pick:
 get(f {ty}first) ({ty}first)
 put(f {ty}second) ({ty}second)
struct Picker: tag uint
Picker.get(f {ty}first) ({ty}first): f
Picker.put(f {ty}second) ({ty}second): f
observe(dst const *a.R) uint!first:
 if dst.x==42: fail first
 dst.x
replace(dst const *a.R) uint!second:
 if dst.x==42: fail second
 trust {{ q=(dst as uint) as *a.R; *q=b.R{{7}} }}
 dst.x
"""
    dest = "w[1]" if write else "other"
    call = f"""h=Picker{{1}}
 picker=(&h) as Pick
 read=picker.get(observe)
 h2=Picker{{2}}
 writer=(&h2) as Pick
 change=writer.put(replace)
 other=c.make()
 _=read(&w[1]) catch {{first: 0}}
 _=change(&{dest}) catch {{second: 0}}
 """
    tail = _AT if write else "w[1].read(p)\n"
    return f"fallible {kind} write to {dest}", decl, call + tail, "abc" if write else "a"


_SYNC = """iface Set: apply(dst const *a.R) int uses io
struct Setter: tag uint
Setter.apply(dst const *a.R) int uses io: trust { write_fd(1,"".ptr,0) }
"""
_SYNC_CALL = """h=Setter{1}
 s=(&h) as Set
 _=s.apply(&w[1])
 w[1].read(p)
"""


def _opaque_cases():
    for kind in ("fn", "Fn"):
        yield _fallible(kind, False)
        yield _fallible(kind, True)
    yield "synchronous output with a const pointer", _SYNC, _SYNC_CALL, "a"
    for param, body, arg in ((_CONST_PTR, _REPLACE_PTR, "&w[1]"), (_CONST_SLICE, _REPLACE_SLICE, "w[1..2]")):
        wrapped = "trust { " + body.replace("\n ", "; ") + " }"
        yield _unknown("fn", param, body, arg, " uses mem", "abc")
        for kind in ("fn", "Fn"):
            yield _unknown(kind, param, wrapped, arg, "", "abc")
            yield _unknown(kind, param, "_=dst", arg, "", "a")
        yield ("interface with trusted helper " + param,
               _method(param, "", "forward(dst)") + f"forward({param}): {wrapped}\n", _setter(_AT, arg), "abc")
        call = "step0(" + arg + ")\n "
        yield ("deep trusted body " + param, _deep(wrapped, param, "dst", ""), call + _AT, "abc")
        yield ("deep read " + param, _deep("_=dst", param, "dst", ""), call + "w[1].read(p)\n", "a")
        sig = param.split(" ", 1)[1]
        for invoke in (False, True):
            use = "view(dst)" if invoke else "_=view\n _=dst"
            helper = "_=dst" if invoke else "trust { _=dst }"
            decl = _method(param, "", f"view fn({sig})=observe\n {use}") + f"observe({param}): {helper}\n"
            label = "nested read through " if invoke else "uncalled function value with "
            yield label + param, decl, _setter("w[1].read(p)\n", arg), "a"
        yield ("read-only trust block " + param, _method(param, "", "trust { _=dst }"),
               _setter("w[1].read(p)\n", arg), "a")
        if param == _CONST_PTR:
            _, decl, call, routes = _unknown("Fn", param, "_=dst", arg, "", "a",
                                            extra=f"other({param}) uses mem: _=dst\n",
                                            setup="other_fn fn(const *a.R)=other\n _=other_fn\n ")
            yield "pure closure excludes a wider function", decl, call, routes
        else:
            _, decl, call, routes = _unknown("Fn", param, "_=dst", arg, "", "abc", setup="m=7\n ",
                                            callback="|dst| { _=m; " + wrapped + " }")
            yield "capturing closure writes through a const slice", decl, call, routes


_CASES = (
    *_opaque_cases(),
    _adapted(),
    ("possible old global address survives another stateful call",
     _NESTED + _IDLE + _method("", " uses mem state", _SET_NESTED), _SAVED + _BETWEEN + _setter(_AT), "abc"),
    ("interface reads a global address", _GLOBAL + _method("", " uses mem state", _SET_GLOBAL),
     _ADDRESS + _setter(_AT), "abc"),
    ("interface reads a global record with an address", _NESTED + _method("", " uses mem state", _SET_NESTED),
     _SAVED + _setter(_AT), "abc"),
    ("opaque deep function reads a global address", _GLOBAL + _deep(_SET_GLOBAL),
     _ADDRESS + "step0()\n " + _AT, "abc"),
    ("interface writes through a const pointer", _method(_CONST_PTR, " uses mem", _REPLACE_PTR),
     _setter(_AT, "&w[1]"), "abc"),
    ("interface writes through a const slice", _method(_CONST_SLICE, " uses mem", _REPLACE_SLICE),
     _setter(_AT, "w[1..2]"), "abc"),
    ("opaque deep function writes through a const pointer",
     _deep(_REPLACE_PTR, _CONST_PTR, "dst", " uses mem"), "step0(&w[1])\n " + _AT, "abc"),
    ("opaque deep function writes through a const slice",
     _deep(_REPLACE_SLICE, _CONST_SLICE, "dst", " uses mem"), "step0(w[1..2])\n " + _AT, "abc"),
    ("interface without a memory effect preserves a const pointer", _method(_CONST_PTR, "", "_=dst.x"),
     _setter("w[1].read(p)\n", "&w[1]"), "a"),
    ("state-free mem call leaves a global address alone", _GLOBAL + _method("", " uses mem", "_=tag"),
     _ADDRESS + _setter("w[1].read(p)\n"), "a"),
)


def _verify(qq, folder, case, native):
    label, declarations, body, routes = case
    p = AuditProject(folder, qq, qq)
    main = packages(p, False)
    main.write_text(_RECEIVER_IMPORTS + declarations + _ENTRY + body, encoding="utf-8")
    p.run("sync")
    if p.run("check").get("ok") is not True:
        raise AssertionError((label, "checked fixture was rejected"))
    before = p.snapshot(), main.read_bytes()
    actual = p.run("pkg-audit")
    if before != (p.snapshot(), main.read_bytes()):
        raise AssertionError((label, "package audit modified inputs"))
    _run(p, [qq, "run", "-t", "interp"], 9)
    if native:
        executable = p.base / "verified"
        _run(p, [qq, "build", "--release", "--verify-output", "-t", "x86_64-linux", "-o", executable], 0)
        _run(p, [executable], 9)
    expected = [{"package": pkg, "capability": "mem",
                 "required_by": [{"function": "helper.R.read", "file": path, "line": 4}]}
                for alias, pkg, path in _MOUNTS if alias in routes]
    print(json.dumps({"case": label, "actual": actual, "expected": expected, "exact": actual == expected},
                     sort_keys=True), flush=True)
    return actual == expected


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--qq", type=Path, default=ROOT / "bin/qq")
    parser.add_argument("--native", action="store_true")
    args = parser.parse_args()
    with TemporaryDirectory(prefix="qq-audit-opaque-writes-") as directory:
        folder = Path(directory)
        matched = sum(_verify(args.qq.resolve(), folder / str(i), case, args.native) for i, case in enumerate(_CASES))
    if matched != len(_CASES):
        raise AssertionError(f"{matched}/{len(_CASES)} exact opaque-write cases")
    print(f"PASS {matched} checked opaque-write cases")


if __name__ == "__main__":
    main()
